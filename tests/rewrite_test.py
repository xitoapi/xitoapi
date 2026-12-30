"""Tests the source changes that `xito build` makes to an XitoAPI app."""
import ast
import importlib.util
import pathlib
import re
import sys
import tempfile
import textwrap
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))
from xito_cli import link
from xitoapi_build import App, BuildError, Library, check, prepare, rewrite
from xitoapi_build.modules import uses_xitoapi

HEAD = """\
from typing import Annotated, Dict, List, Optional
from xitoapi import BaseModel, Depends, Query, Request, XitoAPI, JSONResponse
app = XitoAPI()
def get_db(): return 1
class Item(BaseModel):
    name: str
"""

# An installed package. Codon reads its .py files too, as .codon files.
PACKAGE = {
    "__init__.py": """\
        from .tables import Table, Table as Renamed, Made, Filled, Mixin
        from .schemas import Schema, Child
        from .syntax import Native
        from .stars import *
        from .missing_later import Gone
        Alias = Table
        Id = int
        Schemas = list[Schema]
        def connect(): return 1
        """,
    "tables.codon": """\
        class Base:
            T: type
        class Table(Base):
            id: int
        class Made(Base):
            id: int
            def __init__(self, q: str): self.id = len(q)
        class Filled(Base):
            id: int = 1
        class Mixin: pass
        """,
    "schemas.py": """\
        import xitoapi
        from xitoapi.models import BaseModel as Direct
        class Schema(xitoapi.BaseModel):
            id: int
        class Child(Schema): pass
        class Other(Direct): pass
        """,
    "stars.py": "class Starred: pass\n",
    "missing_later.py": "from not_installed import Gone\n",
    "syntax.codon": "from C import puts(cobj)\nclass Native: pass\n",
}
# An installed package with a table of another package's ORM, and a schema.
MEDIA = {
    "__init__.py": "from .models import Media\nfrom .schemas import MediaOut\n",
    "models.py": "from shop import Table\nclass Media(Table):\n    id: int\n    path: str\n",
    "schemas.py": """\
        from typing import List, Optional
        from shop.schemas import Schema
        from xitoapi import BaseModel
        from .models import Media
        LIMIT = 10
        class MediaOut(BaseModel):
            id: int
            tags: List[str] = []
            limit: int = LIMIT
        class Album(Schema):
            media: "List[MediaOut]"
        class Bad(BaseModel):
            media: Media
        class Holder(BaseModel):
            bad: Optional[Bad] = None
        def bad(): return Bad(media=Media())
        """,
}
# Packages that pass BaseModel on.
BASES = {"bases": {
    "__init__.py": """\
        import xitoapi
        import xitoapi as x
        from xitoapi import BaseModel, BaseModel as Renamed
        from .inner import Direct, Assigned
        from .stars import *
        from . import inner
        Base = BaseModel
        Again = Base
        Dotted = xitoapi.BaseModel
        """,
    "inner.py": "from xitoapi.models import BaseModel as Direct\nAssigned = Direct\n",
    "stars.py": "from xitoapi import *\nfrom xitoapi import BaseModel as Starred\n",
}, "chain": {
    "__init__.py": "import bases\nfrom bases import Base as Far, BaseModel\nFurther = bases.Again\nfrom .own import Own\n",
    "own.py": "from typing import List\nfrom bases import Base\nclass Own(Base):\n    tags: List[int] = []\n",
}}
USES_MEDIA = """\
from media_library import Media
async def f(id: int):
    media = await Media.query().where("id", id).first()
    return JSONResponse({"path": media.path})
"""


def unguarded(text):
    """`text` without the checks after classes that may be models."""
    return re.sub(r"[~\r]if hasattr\(.*", "", text)


class Case(unittest.TestCase):
    maxDiff = None
    package = None  # the directory of a real package to use too
    packages = {"shop": PACKAGE, "media_library": MEDIA}

    def library(self, tmp):
        """What Codon imports from, with `packages`."""
        library = tmp / "lib"
        for package, files in self.packages.items():
            (tmp / package).mkdir()
            for name, text in files.items():
                (tmp / package / name).write_text(textwrap.dedent(text), "utf-8")
            link(library, package, tmp / package)
        if self.package:
            link(library, self.package.name, self.package)
        return Library(library)

    def rewrite(self, files):
        """The new text of each file, with "\\r" shown as "~"."""
        if isinstance(files, str):
            files = {"app.py": files}
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve() / "app"
            for name, text in files.items():
                files[name] = textwrap.dedent(text)
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_text(files[name], "utf-8")
            app = App(root / "app.py", shown=pathlib.Path(), library=self.library(root.parent))
            out = {path.relative_to(root).as_posix(): text for path, text in rewrite(app).items()}
        for name, text in out.items():
            self.assertEqual(text.count("\n"), files[name].count("\n"), name)
            if name.endswith(".py"):
                ast.parse(text)
        return {name: text.replace("\r", "~") for name, text in out.items()}

    def body(self, text):
        """The rewritten form of `text`, which comes after HEAD."""
        out = self.rewrite(HEAD + textwrap.dedent(text))["app.py"]
        return "\n".join(out.split("\n")[HEAD.count("\n"):])

    def fails(self, files, message, line=None, name="app.py"):
        with self.assertRaises(BuildError) as caught:
            if isinstance(files, str):
                self.body(files)
            else:
                self.rewrite(files)
        self.assertIn(message, str(caught.exception))
        self.assertEqual(str(caught.exception.path), name)
        if line is not None:
            offset = HEAD.count("\n") if isinstance(files, str) else 0
            self.assertEqual(caught.exception.line - offset, line, str(caught.exception))


class Uses(unittest.TestCase):
    def uses(self, files):
        with tempfile.TemporaryDirectory() as tmp:
            for name, text in files.items():
                path = pathlib.Path(tmp, name)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(text, "utf-8")
            return uses_xitoapi(pathlib.Path(tmp, "app.py"))

    def test_finds_every_form_of_import(self):
        for text in ("from xitoapi import XitoAPI", "import xitoapi", "import os, xitoapi as x", "x = 1; import xitoapi",
                     "if True: import xitoapi", "try:\n\tfrom  xitoapi  import (\n  XitoAPI)", "import os, \\\n xitoapi",
                     "from C import getpid() -> i32\nfrom xitoapi import XitoAPI"):
            with self.subTest(text):
                self.assertTrue(self.uses({"app.py": text}))

    def test_follows_the_modules_of_the_app(self):
        user = "from xitoapi import XitoAPI"
        for files in ({"app.py": "import a", "a.py": user}, {"app.py": "from pkg import (\n  x,\n  a)", "pkg/a.py": user},
                      {"app.py": "import pkg.a", "pkg/a.py": "from ..b import c", "b.py": user},
                      {"app.py": "from C import getpid() -> i32\nimport a", "a.codon": user},
                      {"app.py": "import pkg", "pkg/__init__.py": "from . import a", "pkg/a.py": user}):
            with self.subTest(files):
                self.assertTrue(self.uses(files))

    def test_other_apps(self):
        for files in ({"app.py": "from xito import Xito"}, {"app.py": "import xitoapi2\nxitoapi = 1 # import xitoapi"},
                      {"app.py": "import a", "a.py": "import app", "b.py": "import xitoapi"}):
            with self.subTest(files):
                self.assertFalse(self.uses(files))


class Modules(Case):
    def test_only_reachable_modules(self):
        out = self.rewrite({"app.py": "from a import x\nimport pkg.b\nimport os\n", "a.py": "x = 1\n",
                            "pkg/b.py": "from .c import y\n", "pkg/c.py": "y = 1\n",
                            "broken.py": "def (\n"})
        self.assertEqual(sorted(out), ["a.py", "app.py", "pkg/b.py", "pkg/c.py"])

    def test_a_reachable_file_must_parse(self):
        self.fails({"app.py": "import a\n", "a.py": "x = 1\ndef (\n"}, "cannot parse", 2, "a.py")

    def test_codon_files_win_and_stay_as_they_are(self):
        out = self.rewrite({"app.py": "import a\n", "a.py": "x = 1\n", "a.codon": "x = 2\n"})
        self.assertEqual(out["a.codon"], "x = 2\n")
        self.assertNotIn("a.py", out)

    def test_absolute_imports_inside_a_package(self):
        out = self.rewrite({"app.py": "from pkg.sub.c import f\n", "models.py": "A = 1\n", "pkg/b.py": "B = 1\n",
                            "pkg/sub/c.py": "from models import A as Z\nfrom pkg.b import (\n    B,\n)\ndef f(): pass\n"})
        self.assertEqual(out["pkg/sub/c.py"],
                         "from ...models import A as Z\nfrom ..b import B\n\n\ndef f(): pass\n")

    def test_modules_imported_from_packages(self):
        out = self.rewrite({"app.py": "from pkg import b, X, c as d\nfrom pkg.b import B\nclass D(d.C): pass\n",
                            "pkg/__init__.py": "X = 1\n",
                            "pkg/b.py": "from pkg import c\nfrom . import c as e\nimport models, os\nB = 1\n",
                            "pkg/c.py": "import models as m\nclass C(m.M): pass\n",
                            "models.py": "from xitoapi import BaseModel\nclass M(BaseModel): x: int\n"})
        self.assertTrue(out["app.py"].startswith(
            "import pkg.b as b~import pkg.c as d~from pkg import X\nfrom pkg.b import B\n"), out["app.py"])
        self.assertIn("x: int", out["app.py"])
        self.assertEqual(out["pkg/b.py"], "from . import c as c\nfrom . import c as e\n"
                                          "from .. import models as models~import os\nB = 1\n")

    def test_imports_that_cannot_work(self):
        self.fails({"app.py": "import a.c\n", "a/c.py": "from pkg import b\n", "pkg/b.py": ""},
                   "'b' is a module", 1, "a/c.py")
        self.fails({"app.py": "import pkg.a\n", "pkg/a.py": "import pkg.b\n", "pkg/b.py": ""},
                   "from pkg.b import", 1, "pkg/a.py")
        self.fails({"app.py": "from .nope import b\n"}, "no module named '.nope'", 1)
        for name in ("fastapi", "pydantic", "starlette.responses", "uvicorn", "xito.routing"):
            self.fails({"app.py": f"\nfrom {name} import x\n"}, f"'{name}' is not available", 2)
        self.fails({"app.py": "from xitoapi import Header\n"}, "xitoapi has no Header", 1)
        self.fails({"app.py": "from xitoapi.params import Query\n"}, "not from its submodules", 1)

    def test_names_codon_does_not_have(self):
        out = self.rewrite("from __future__ import annotations\nfrom typing import Annotated\n"
                           "from typing import Annotated, List\n")
        self.assertEqual(out["app.py"], "pass\npass\nfrom typing import List\n")


INIT = "def __init__(self, *, {0}):~        {1}~    def __xito__(self, *, {0}): pass"


class Models(Case):
    def test_a_model_gets_an_init(self):
        self.assertEqual(self.body("""\
            class A(BaseModel):
                "text"
                x: int  # é
                tags: List["A"] = []  # note
            """), "class A(BaseModel):\n"
            '    "text"\n    x: int  # é\n    tags: List[A]~    '
            + INIT.format("x: int, tags: List[A] = List[A]()",
                          "self.x = _xito_own(x)~        self.tags = _xito_own(tags)") + "  # note\n")

    def test_inheritance(self):
        out = self.body("""\
            class A(BaseModel):
                a: int
                b: int = 1
                def total(self): return self.a + self.b
                def name(self): return "a"
            class B(A):
                c: str
                b: float = 2.0
                def name(self): return "b"
            class C(B): pass
            """)
        b = out.split("class B(")[1].split("class C(")[0]
        self.assertTrue(b.startswith("_xito_BaseModel):\n    a: int~    b: float~    c: str\n    pass\n"), b)
        self.assertIn("(self, *, a: int, b: float = 2.0, c: str)", b)
        self.assertEqual((b.count("def total"), b.count("def name")), (1, 1))
        c = out.split("class C(")[1]
        self.assertTrue(c.startswith("_xito_BaseModel): ~    a: int~    b: float~    c: str~    pass~    def"), c)
        self.assertIn("def total", c)
        self.assertIn("return 'b'", c)

    def test_across_modules(self):
        out = self.rewrite({"app.py": "from pkg.a import A\nfrom typing import List\nLIMIT = 9\n"
                                      "class B(A):\n    y: int\n",
                            "pkg/a.py": "import math\nfrom typing import List, Optional as O\n"
                                        "from xitoapi import BaseModel\nLIMIT = 5\nclass Part(BaseModel): n: int\n"
                                        "class A(BaseModel):\n    p: List[Part]\n    q: O[int] = LIMIT\n"
                                        "    def f(self): return math.sqrt(LIMIT) + len(self.p)\n"})["app.py"]
        for text in ("from .pkg.a import Part as _xito_pkg_a_Part~", "from .pkg.a import LIMIT as _xito_pkg_a_LIMIT~",
                     "import math as _xito_pkg_a_math~", "from typing import Optional as _xito_pkg_a_O~",
                     "p: List[_xito_pkg_a_Part]~", "_xito_pkg_a_math.sqrt(_xito_pkg_a_LIMIT) + len(self.p)",
                     "_xito_B_q: _xito_pkg_a_O[int] = _xito_pkg_a_LIMIT~"):
            self.assertIn(text, out)

    def test_base_found_through_aliases(self):
        for use in ("from a import *\nclass B(A): pass\n", "import a\nclass B(a.A): pass\n",
                    "import a as z\nclass B(z.A): pass\n", "from b import C\nX = C\nclass B(X): pass\n",
                    "def f():\n    from a import A\n    class B(A): pass\n"):
            with self.subTest(use):
                out = self.rewrite({"app.py": "import b\n" + use, "b.py": "from a import A as C\n",
                                    "a.py": "import xitoapi\nclass A(xitoapi.BaseModel): secret: int\n"})
                self.assertIn("class B(_xito_BaseModel)", out["app.py"])
                self.assertIn("secret: int~", out["app.py"])

    def test_a_repeated_import_is_clear(self):
        self.assertIn("name: str~", self.body("from xitoapi import BaseModel\nclass A(Item): pass\n"))

    def test_a_shared_default_is_kept_for_comparison(self):
        out = self.body("class A(BaseModel):\n    i: Item = Item(name='x')\n")
        self.assertIn("_xito_A_i: Item = Item(name='x')~class A(", out)
        self.assertIn("i: Item = _xito_A_i", out)
        self.assertIn("self.i = _xito_own(i, _xito_A_i)", out)

    def test_other_classes_stay(self):
        text = "class A: pass\nclass B(A): pass\nclass E(ValueError): pass\n"
        self.assertEqual(self.body(text), text)

    def test_rejected(self):
        for text, message, line in (
                ("class A(make()): pass", "cannot tell what the base class make()", 1),
                ("if app: X = Item\nelse: X = BaseModel\nclass A(X): pass", "cannot tell what", 3),
                ("class M: pass\nclass A(Item, M): pass", "only one base class", 2),
                ("class A(Item):\n    def f(self): return super().f()", "super is not supported", 2),
                ("class A(BaseModel):\n    def __init__(self): pass", "__init__ is not supported", 2),
                ("class A(BaseModel):\n    model_config = {}", "'model_config = {}' is not supported", 2),
                ("class A(BaseModel):\n    class Config: pass", "'class Config:' is not supported", 2),
                ("class A(BaseModel):\n    _x: int = 1", "_x is not supported", 2),
                ("class A(BaseModel):\n    x = 1", "'x = 1' is not supported", 2),
                ("class A(BaseModel, frozen=True): pass", "class arguments", 1),
                ("class A(BaseModel):\n    @get_db\n    def f(self): pass", "@get_db is not supported", 3),
                ("from typing import ClassVar\nclass A(BaseModel):\n    x: ClassVar[int] = 1", "ClassVar", 3),
                ("class A(BaseModel):\n    x: Annotated[int, 1]", "Annotated", 2),
                ("class A(Item): pass\nisinstance(1, Item)", "would be False for its subclasses", 2),
                ("class A(BaseModel):\n    x: Optional[dict]", "x: dict needs the types inside it", 2),
                ("class A(BaseModel):\n    x: Dict[str, List]", "x: List needs the types inside it", 2),
                ("class A(BaseModel):\n    x: int = None", "x: write Optional[int]", 2),
                ("def f():\n    class A(BaseModel): x: int\n    return A\nX = f()\nclass B(X): pass", "cannot tell", 5)):
            with self.subTest(text):
                self.fails(text, message, line)

    def test_models_belong_in_py_files(self):
        self.fails({"app.py": "import a\n", "a.codon": "from xitoapi import BaseModel\nclass A(BaseModel): pass\n"},
                   "in a .py file", 2, "a.codon")



class Packages(Case):
    """Classes that come from an installed package."""

    def test_other_classes_stay(self):
        for name, text in {
                "import": "from shop import Table\nclass A(Table): id: int\n",
                "import as": "from shop import Table as T\nclass A(T): id: int\n",
                "renamed there": "from shop import Renamed\nclass A(Renamed): id: int\n",
                "variable there": "from shop import Alias\nclass A(Alias): id: int\n",
                "variable here": "from shop import Table\nBase = Table\nclass A(Base): id: int\n",
                "module": "import shop\nclass A(shop.Table): id: int\n",
                "module as": "import shop as s\nclass A(s.Table): id: int\n",
                "submodule": "from shop.tables import Table\nclass A(Table): id: int\n",
                "submodule as": "from shop import tables\nclass A(tables.Table): id: int\n",
                "star here": "from shop import *\nclass A(Table): id: int\n",
                "star there": "from shop import Starred\nclass A(Starred): id: int\n",
                "subclass": "from shop import Table\nclass A(Table): id: int\nclass B(A): pass\n",
                "two bases": "from shop import Table, Mixin\nclass A(Table, Mixin): id: int\n"}.items():
            with self.subTest(name):
                self.assertEqual(self.body(text), text)

    def test_a_subclass_in_another_module(self):
        files = {"app.py": "from tables import A\nclass B(A): pass\n",
                 "tables.py": "from shop import Table\nclass A(Table): id: int\n"}
        self.assertEqual(self.rewrite(dict(files)), files)

    def test_a_table_defined_in_a_package(self):
        self.assertEqual(self.body(USES_MEDIA), USES_MEDIA)
        self.body(USES_MEDIA.replace("async def", '@app.get("/")\nasync def'))
        text = "from media_library import Media\nclass Video(Media): seconds: int\n"
        self.assertEqual(self.body(text), text)

    def test_unknown_classes_stay(self):
        """Codon then checks that they are not models."""
        for text in ("from not_installed import Model\nclass A(Model): id: int\n",
                     "from not_installed import *\nclass A(Model): id: int\n",
                     "import not_installed\nclass A(not_installed.Model): id: int\n",
                     "from shop import Gone\nclass A(Gone): id: int\n",
                     "from shop import Nothing\nclass A(Nothing): id: int\n",
                     "from shop import Native\nclass A(Native): id: int\n"):
            with self.subTest(text):
                out = self.body(text)
                self.assertIn("~if hasattr(A, '__xito_model__'): compile_error(\"app.py:8: this model", out)
                self.assertEqual(unguarded(out), text)

    def test_models_work(self):
        head = "import media_library, shop\nfrom media_library import MediaOut\n"
        for use in ('@app.post("/")\ndef f(m: MediaOut) -> List[MediaOut]: return [m]\n',
                    '@app.post("/")\ndef f(m: List[media_library.MediaOut]) -> shop.Schemas: pass\n',
                    '@app.get("/", response_model=Optional[MediaOut])\ndef f(): pass\n',
                    "class A(BaseModel):\n    m: Dict[str, MediaOut] = {}\n"):
            with self.subTest(use):
                self.body(head + use)
        self.assertIn("response_model=shop.Schema", self.body(
            'import shop\n@app.get("/")\ndef f() -> shop.Schema: pass\n'))
        self.fails(head + '@app.post("/")\ndef f(a: MediaOut, b: shop.Schema): pass', "a second body parameter")

    def test_base_model_from_a_package(self):
        self.packages = BASES
        fields = "    tags: List[int] = []\n"
        expected = self.body(f"class A(BaseModel):\n{fields}").partition("\n")[2]
        self.assertIn("def __init__(self, *, tags: List[int] = List[int]())", expected)
        for name in ("bases.BaseModel", "bases.Renamed", "bases.Base", "bases.Again", "bases.Dotted", "bases.Direct",
                     "bases.Assigned", "bases.Starred", "bases.xitoapi.BaseModel", "bases.x.BaseModel",
                     "bases.inner.Direct", "bases.inner.Assigned", "chain.Far", "chain.BaseModel", "chain.Further",
                     "chain.bases.Base"):
            package, _, inner = name.partition(".")
            forms = [f"import {package}\nclass A({name}):\n", f"import {package} as p\nclass A(p.{inner}):\n",
                     f"import {package}\nLocal = {name}\nclass A(Local):\n"]
            if "." not in inner:
                forms += [f"from {package} import {inner}\nclass A({inner}):\n",
                          f"from {package} import {inner} as M\nclass A(M):\n",
                          f"from {package} import *\nclass A({inner}):\n"]
            for form in forms:
                with self.subTest(form):
                    text = self.rewrite("from typing import List\n" + form + fields)["app.py"]
                    self.assertEqual(text.partition("class A(")[2].partition("\n")[2], expected)
        out = self.body("import bases\nclass A(bases.Base):\n    a: int\nclass B(A):\n    b: int\n")
        self.assertIn("def __init__(self, *, a: int, b: int)", out)
        out = self.rewrite({"app.py": "from base import Base\nclass A(Base): a: int\n",
                            "base.py": "from chain import Far as Base\n"})["app.py"]
        self.assertIn("def __init__(self, *, a: int)", out)
        self.assertIn("def __init__(self, *, tags: List[int] = List[int]())",
                      self.build({"app.py": "from chain import Own\n"}, BASES)["chain/own.codon"])
        self.fails("import bases\nclass A(bases.Base): a: list", "a: list needs the types inside it")

    def test_a_model_that_inherits_one(self):
        out = self.body("from media_library import MediaOut\nclass VideoOut(MediaOut): seconds: int\n")
        name = "_xito_media_library_schemas_LIMIT"
        self.assertIn(f"from media_library.schemas import LIMIT as {name}~", out)
        self.assertIn("class VideoOut(_xito_BaseModel):", out)
        self.assertIn("def __init__(self, *, id: int, tags: List[str] = List[str](), "
                      "limit: int = _xito_VideoOut_limit, seconds: int):", out)
        self.assertIn(f"_xito_VideoOut_limit: int = {name}~", out)
        nested = self.rewrite({"app.py": "from a.b import C\n",
                               "a/b.py": "from media_library.schemas import Album\nclass C(Album): pass\n"})["a/b.py"]
        self.assertIn("from media_library.schemas import MediaOut as _xito_media_library_schemas_MediaOut", nested)

    def test_unsupported_models(self):
        for use, line in (("class A(Bad): pass", 2), ('@app.post("/")\ndef f(m: Bad): pass', 3),
                          ('@app.get("/")\ndef f() -> List[Bad]: pass', 2),
                          ('@app.post("/")\ndef f(m: Holder): pass', 3)):
            with self.subTest(use), self.assertRaises(BuildError) as raised:
                self.body(f"from media_library.schemas import Bad, Holder\n{use}")
            self.assertRegex(str(raised.exception), r"schemas\.py:13: .*Media is not a model")

    def build(self, files, packages=None, whole=False):
        """What `xito build` hands to Codon: the source of each package file it changed.
        `whole` links the directory of a package instead of its files, as CODON_PATH does."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            sources = {}
            for package, texts in (packages or self.packages).items():
                for name, text in texts.items():
                    path = root / package / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(textwrap.dedent(text), "utf-8")
                    sources[path] = path.read_bytes()
                if whole:
                    (root / "lib").mkdir(exist_ok=True)
                    (root / "lib" / package).symlink_to(root / package)
                else:
                    link(root / "lib", package, root / package)
            for name, text in files.items():
                (root / "app" / name).parent.mkdir(parents=True, exist_ok=True)
                (root / "app" / name).write_text(HEAD + text, "utf-8")
            _, names = prepare(root / "app/app.py", root / "tmp", root / "lib")
            for path, source in sources.items():
                self.assertEqual(path.read_bytes(), source, "an installed file changed")
            changed = {path: shown for path, shown in names if root / "lib" in path.parents}
            for path, shown in changed.items():
                self.assertFalse(path.is_symlink())
                self.assertIn(shown, sources)
                self.assertEqual(path.read_bytes().count(b"\n"), sources[shown].count(b"\n"))
            for package in {path.relative_to(root / "lib").parts[0] for path in changed} - {"xitoapi"}:
                self.assertFalse([path for path in (root / "lib" / package).rglob("*") if path.is_symlink()])
            return {path.relative_to(root / "lib").as_posix(): path.read_bytes().decode().replace("\r", "~")
                    for path, shown in changed.items() if path.read_bytes() != sources[shown]}

    def test_package_files_are_copied_and_changed(self):
        app = {"app.py": "from media_library import Media\n"}
        out = self.build(app)
        self.assertEqual(set(out), {"shop/schemas.codon", "media_library/schemas.codon"})
        media = out["media_library/schemas.codon"]
        for name, text in out.items():
            ast.parse(text.replace("~", "\n"), name)
        self.assertIn("def __xito__(self, *, id: int, tags: List[str] = List[str](), "
                      "limit: int = _xito_MediaOut_limit): pass", media)
        self.assertIn("def __init__(self, *, id: int, media: List[MediaOut]):", media)
        self.assertIn("Media is not a model", media[media.index("class Bad"):media.index("class Holder")])
        self.assertIn("compile_error(", media[media.index("class Holder"):])

    def test_a_linked_directory(self):
        packages = {"shop": {"__init__.codon": "from .sub.schemas import S\n", "sub/__init__.codon": "",
                             "sub/schemas.py": "from xitoapi import BaseModel\nclass S(BaseModel): id: int\n"}}
        self.assertEqual(set(self.build({"app.py": "from shop import S\n"}, packages, whole=True)),
                         {"shop/sub/schemas.py"})

    def test_packages_without_models_stay(self):
        packages = {"shop": {"__init__.py": "class Table: pass\n"}}
        self.assertEqual(self.build({"app.py": "from shop import Table\n"}, packages), {})
        self.assertEqual(self.build({"app.py": "x = 1\n"}), {})

    def test_the_same_name_in_app_and_package(self):
        out = self.body("import media_library\nclass MediaOut(BaseModel): id: str\n"
                        "class B(media_library.schemas.Album): pass\nclass C(MediaOut): pass\n")
        self.assertIn("media: List[_xito_media_library_schemas_MediaOut]", out)
        self.assertIn("def __init__(self, *, id: str):", out[out.index("class C("):])

    def test_isinstance_in_a_package(self):
        packages = {"shop": {"__init__.py": "from xitoapi import BaseModel\nclass S(BaseModel): id: int\n"
                                            "def is_s(x): return isinstance(x, S)\n"}}
        with self.assertRaisesRegex(BuildError, "__init__.py:3: .*isinstance with S"):
            self.build({"app.py": "from shop import S\nclass T(S): pass\n"}, packages)
        self.assertEqual(set(self.build({"app.py": "from shop import S\n"}, packages)), {"shop/__init__.codon"})

    def test_an_app_on_python(self):
        """It has no build directory, so the packages are found as Python finds them."""
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp).resolve()
            self.library(root)
            (root / "app").mkdir()
            file = root / "app/app.py"
            sys.path.insert(0, str(root))
            self.addCleanup(sys.path.remove, str(root))
            route = '@app.post("/")\ndef f(m: {0}) -> {0}: return m\n'
            file.write_text(f"{HEAD}from media_library import MediaOut\n{route.format('MediaOut')}", "utf-8")
            check(file)
            file.write_text(f"{HEAD}from media_library import Media\n{route.format('Media')}", "utf-8")
            with self.assertRaisesRegex(BuildError, "Media is not a model"):
                check(file)

    def test_use_as_json(self):
        head = "import shop\nimport not_installed\nclass A(shop.Table): id: int\nclass U(not_installed.M): id: int\n"
        unclear = "cannot tell whether U is a model"
        for use, message in (
                ('@app.get("/")\ndef f() -> A: pass', "A is not supported as a response type"),
                ('@app.get("/", response_model=A)\ndef f(): pass', "A is not supported as a response type"),
                ('@app.get("/")\ndef f() -> Optional[A]: pass', "Optional[A] is not supported as a response type"),
                ("class C(Item, A): pass", "only one base class"),
                ('@app.get("/")\ndef f() -> U: pass', unclear),
                ('@app.get("/", response_model=List[U])\ndef f(): pass', unclear),
                ('@app.post("/")\ndef f(u: U): pass', unclear),
                ('@app.post("/")\ndef f(u: Optional["U"] = None): pass', unclear),
                ('Us = List[U]\n@app.post("/")\ndef f(u: Us): pass', unclear),
                ('def d(u: U): pass\n@app.post("/")\ndef f(x: int = Depends(d)): pass', unclear),
                ("class C(BaseModel):\n    u: Dict[str, U]", unclear),
                ('@app.post("/")\ndef f(u: not_installed.M): pass', "cannot tell what not_installed.M is"),
                ('@app.post("/")\ndef f(a: A): pass', "A is not a model"),
                ('@app.post("/")\ndef f(a: List[shop.Table]): pass', "shop.Table is not a model"),
                ('@app.get("/")\ndef f() -> List[A]: pass', "A is not a model"),
                ('@app.get("/")\ndef f() -> shop.Table: pass', "shop.Table is not a model"),
                ("class C(BaseModel):\n    a: Optional[A]", "A is not a model")):
            with self.subTest(use):
                self.fails(head + use, message)

    def test_use_as_a_dependency(self):
        head = "import shop\nimport not_installed\nclass A(shop.Table): id: int\nclass U(not_installed.M): pass\n"
        route = '@app.get("/")\ndef f('
        for parameter, message in (
                ("a: A = Depends()", "A is not supported as a dependency: it has no __init__, "
                                     "so nothing would set its field id"),
                ("a=Depends(A)", "nothing would set its field id"),
                ("a: Annotated[A, Depends()]", "nothing would set its field id"),
                ("a: shop.Table = Depends()", "nothing would set its field id"),
                ("a=Depends(shop.Table)", "nothing would set its field id"),
                ("a: U = Depends()", "cannot tell what its base class not_installed.M is"),
                ("a: not_installed.M = Depends()", "cannot tell what not_installed.M is"),
                ("a: shop.Schema = Depends()", "the model Schema is not supported as a dependency"),
                ("a=Depends(shop.Schema)", "the model Schema is not supported as a dependency")):
            with self.subTest(parameter):
                self.fails(head + route + parameter + "): pass", message)

    def test_dependencies_that_work(self):
        head = ("import shop\nimport not_installed\nfrom shop import Id, Made\n"
                "class U(not_installed.M):\n    id: int\n    def __init__(self, id: int): self.id = id\n"
                "def get() -> shop.Table: return shop.Table()\n")
        for parameter in ("a: Made = Depends()", "a: shop.Made = Depends(shop.Made)", "a: shop.Filled = Depends()", "a: U = Depends()", "a: shop.Table = Depends(get)",
                          "a: int = Depends(shop.connect)", "a: int = Depends(not_installed.connect)", "a: Id = 1"):
            text = f"{head}def f({parameter}): pass\n"
            with self.subTest(parameter):
                self.assertEqual(unguarded(self.body(f'{text}app.get("/")(f)\n')), f'{text}app.get("/")(f)\n')
                self.body(f'{head}@app.get("/")\ndef f({parameter}): pass\n')

    def test_classes_that_would_have_unset_fields(self):
        head = ("import shop\nclass Plain:\n    page: int\n    size: int = 10\n"
                "@dataclass\nclass Data:\n    size: int = 10\nclass Field(Plain): pass\n"
                "class Init:\n    page: int\n    def __init__(self, page: int = 1): self.page = page\n"
                "class More(Init):\n    extra: int\nclass Last(More): pass\nclass Default(Init):\n    extra: int = 1\n"
                "class FromPlain(Plain):\n    page: int = 1\n    other: int\n"
                "class Other:\n    x: int = 1\nclass Several(Other, Init): pass\n"
                "class Of(shop.Table): pass\n")
        for name, message in (
                ("Plain", "it has no __init__, so nothing would set its field page. "
                          "Add an __init__ to Plain that sets every field"),
                ("Field", "nothing would set its field page. Add an __init__ to Field"),
                ("FromPlain", "nothing would set its field other"),
                ("Data", "Data is a dataclass, so a request would not set its field size"),
                ("More", "the __init__ that it inherits from Init would not set its field extra. "
                         "Add an __init__ to More that calls super().__init__(...) and sets it"),
                ("Last", "the __init__ that it inherits from Init would not set its field extra"),
                ("Default", "the __init__ that it inherits from Init would not set its field extra"),
                ("Several", "it inherits fields or an __init__ from more than one class"),
                ("Of", "Add an __init__ to Of")):
            for use in (f'@app.get("/")\ndef f(a: {name} = Depends()): pass',
                        f'@app.get("/")\ndef f(a=Depends({name})): pass',
                        f'@app.get("/")\ndef f(a: Annotated[{name}, Depends()]): pass',
                        f'def d(a: {name} = Depends()) -> int: return 1\n@app.get("/")\ndef f(x: int = Depends(d)): pass',
                        f'class D:\n    x: int\n    def __init__(self, a: {name} = Depends()): self.x = 1\n'
                        '@app.get("/")\ndef f(d: D = Depends()): pass'):
                with self.subTest(use):
                    self.fails(head + use, message)

    def test_inherited_init(self):
        head = "import shop\nclass Init:\n    def __init__(self, page: int): self.page = page\n"
        tail = '\n@app.get("/")\ndef f(a: A = Depends()): pass\n'
        for text, marked in (
                ("class A(Init): pass", "class A(Init): ~    pass~    def __xito_base__(): return Init"),
                ("class A(Init):\n  def go(self): return self.page",
                 "class A(Init):\n  def go(self): return self.page~  def __xito_base__(): return Init"),
                ("class A(shop.Made): pass", "return shop.Made")):
            with self.subTest(text):
                body = self.body(head + text + tail)
                self.assertIn(marked, body)
                if "shop." not in text:
                    self.assertIn("page: int~", body)
        body = self.body(head + "class M(Init): pass\nclass A(M): pass" + tail)
        self.assertIn("return Init", body)
        self.assertIn("return M", body)

    def test_classes_with_nothing_unset(self):
        for text in ("class A: pass", "class A:\n    x: int = 1", "class M:\n    x: int = 1\nclass A(M):\n    y: int = 1",
                     "class M:\n    x: int\n    def __init__(self): self.x = 1\nclass A(M): pass",
                     "class A:\n    LIMIT = 5\n    def go(self): return 1",
                     "class A:\n    limit: ClassVar[int] = 5",
                     "class M: pass\nclass A(M): pass", "@tuple\nclass A:\n    x: int = 1",
                     "class M:\n    m: int\n    def __init__(self): self.m = 1\n"
                     "class A(M):\n    a: int\n    def __init__(self):\n        super().__init__()\n        self.a = 1"):
            with self.subTest(text):
                self.body(text + '\n@app.get("/")\ndef f(a: A = Depends()): pass\n')

    def test_fields_of_an_installed_base_are_declared(self):
        text = ("import shop\nclass A(shop.Table):\n    def __init__(self, id: int): self.id = id\n"
                "def f(a: A = Depends()): pass\n")
        self.assertEqual(self.body(text), text)

    def test_no_library(self):
        with tempfile.TemporaryDirectory() as tmp:
            file = pathlib.Path(tmp).resolve() / "app.py"
            file.write_text("from shop import Table\nclass A(Table): pass\n", "utf-8")
            self.assertEqual(unguarded(rewrite(App(file))[file]), file.read_text("utf-8"))


@unittest.skipUnless(importlib.util.find_spec("xitosql"), "xitosql is not installed")
class Xitosql(Case):
    packages = {"media_library": {
        **MEDIA, "models.py": "from xitosql import Model\nclass Media(Model):\n    id: int\n    path: str\n"}}
    HEAD = "from xitosql import Database, Model\nclass A(Model):\n    id: int\n    name: str\n"

    @property
    def package(self):
        return pathlib.Path(importlib.util.find_spec("xitosql").submodule_search_locations[0])

    def test_orm_models_stay(self):
        text = self.HEAD + ('@app.get("/")\nasync def f(db: Database = Depends(get_db)):\n'
                            "    return JSONResponse([row.id for row in await A.query().get()])\n")
        self.assertIn(self.HEAD, self.body(text))

    def test_a_table_defined_in_a_package(self):
        self.assertEqual(self.body(USES_MEDIA), USES_MEDIA)
        self.fails('from media_library import Media\n@app.get("/")\ndef f(media: Media = Depends()): pass\n',
                   "nothing would set its field id")

    def test_orm_models_are_not_schemas(self):
        for use, message in (('def f() -> A: pass', "A is not supported as a response type"),
                             ('def f(a: A = Depends()): pass', "nothing would set its field id")):
            with self.subTest(use):
                self.fails(f'{self.HEAD}@app.get("/")\n{use}', message)


class Functions(Case):
    def test_annotated(self):
        self.assertEqual(self.body("""\
            async def f(é: int, db: Annotated[int, Depends(get_db)], n: int,  # é
                        q: Annotated[int, Query(alias="a")] = 5, r: Annotated[Optional["Item"], Query()] = None,
                        *, k: str): pass
            """), """\
async def f(é: int, db: int = Depends(get_db), n: int = _xito_Required(),  # é
            q: int = _xito_with_default(Query(alias='a'), 5), r: Optional[Item] = _xito_with_default(Query(), NoneType()),
            *, k: str): pass
""")

    def test_aliases(self):
        out = self.rewrite({
            "app.py": "from deps import Db as D\nimport deps\nX = D\n"
                      "def f(a: D, b: deps.Db, c: X): pass\n",
            "deps.py": "from typing import Annotated\nfrom xitoapi import Depends\ndef get(): return 1\n"
                       "Db = Annotated[int, Depends(get)]\n"})
        self.assertIn("Db = int~Db__marker = Depends(get)\n", out["deps.py"])
        self.assertIn("from deps import Db as D, Db__marker as D__marker\n", out["app.py"])
        self.assertIn("a: D = D__marker, b: deps.Db = deps.Db__marker", out["app.py"])

    def test_handler_annotations(self):
        for annotation, model in {"Item": "Item", "List[Item]": "List[Item]", "int": "int", '"Item"': "Item",
                                  "list[Item]": "list[Item]", "Dict[str, int]": "Dict[str, int]",
                                  "dict": None, "list": None, "None": None, "JSONResponse": None}.items():
            for kind in ("def", "async def"):
                with self.subTest(annotation, kind=kind):
                    out = self.body(f'@app.get("/")\n{kind} f() -> {annotation}: return x\n')
                    given = f"response_model={model}, " if model else ""
                    self.assertEqual(out, f"@app.get('/', {given}_route='f (app.py:8)')\n{kind} f() : return x\n")

    def test_decorator_arguments(self):
        out = self.body('@app.post(\n    "/",  # path\n    response_model=Item, status_code=201,\n)\n'
                        "def f() -> int: return x\n")
        self.assertEqual(out, "@app.post('/', status_code=201, response_model=Item, _route='f (app.py:11)'\n\n\n)\n"
                              "def f() : return x\n")
        self.assertNotIn("response_model", self.body(
            '@app.get("/", response_model=None)\ndef f() -> Item: return x\n'))

    def test_optional_results_are_wrapped(self):
        self.assertEqual(self.body("""\
            async def user() -> Item | None:
                if app: return
                if db: return (x or
                               y)
                def inner(): return 1
                app.run()
            @app.get("/")
            def f(u: Annotated[Optional[Item], Depends(user)]) -> Optional[int]: return 1
            def other() -> Optional[int]: return 1
            """), """\
async def user() :
    if app: return _xito_Maybe[Item]()
    if db: return (_xito_Maybe[Item](x or
                   y))
    def inner(): return 1
    app.run()~    return _xito_Maybe[Item]()
@app.get('/', response_model=Optional[int], _route='f (app.py:14)')
def f(u: Optional[Item] = Depends(user)) : return _xito_Maybe[int](1)
def other() -> Optional[int]: return 1
""")
        self.assertIn("pass; return _xito_Maybe[int]()", self.body(
            '@app.get("/")\ndef f() -> Optional[int]: pass\n'))

    def test_other_async_functions_lose_their_annotation(self):
        self.assertEqual(self.body("class S:\n    async def f(self) -> int: return 1\n    def g(self) -> int: return 1\n"),
                         "class S:\n    async def f(self) : return 1\n    def g(self) -> int: return 1\n")

    def test_defaults_inside_query_have_a_type(self):
        self.assertEqual(self.body(
            "def f(a: List[int] = Query([]), b: Optional[int] = Query(default=None), "
            "c: Annotated[List[str], Query()] = []): pass\n"),
            "def f(a: List[int] = Query(List[int]()), b: Optional[int] = Query(default=NoneType()), "
            "c: List[str] = _xito_with_default(Query(), List[str]())): pass\n")

    def test_called_by_position(self):
        self.assertEqual(self.body('@app.get("/")\ndef f(a: int = 1, *, b: str): pass\n').split("\n")[1],
                         "def f(a: int = 1,  b: str = _xito_Required()): pass")

    def test_fields_of_a_dependency_are_declared(self):
        self.assertEqual(self.body("""\
            class D:
                z: int
                def __init__(self, a: Annotated[str, Query()], b: Optional["int"] = None):
                    self.a, n = a, 1
                    self.a = a
                    self.b = b
                    self.n = 0
                    self.z = 1
            def f(d: Annotated[D, Depends(D)]): pass
            """).split("\n")[1], "    a: str~    b: Optional[int]~    n: int~    z: int")

    def test_strings_keep_their_text(self):
        text = 'T = """\n@app.get("/")\nasync def f() -> int: x\n"""\n'
        self.assertEqual(self.body(text), text)

    def test_body_parameters(self):
        self.body('@app.post("/{ids}")\ndef f(a: Item, r: Request, q: List[int] = Query(), n: Optional[int] = None): pass')
        self.body('def d(a: Item): pass\n@app.post("/")\ndef f(a: Item, x=Depends(d)): pass')
        for text in ('@app.post("/")\ndef f(a: Item, b: List[int]): pass',
                     'def d(b: Optional[Item]): pass\n@app.post("/")\ndef f(a: Item, x=Depends(d)): pass',
                     'class D:\n    def __init__(self, b: Dict[str, int]): pass\n@app.post("/")\n'
                     "def f(a: Item, x: Annotated[D, Depends()]): pass"):
            with self.subTest(text):
                self.fails(text, "a second body parameter")

    def test_rejected(self):
        route = '@app.get("/")\n'
        for text, message, line in (
                ("def d():\n    yield 1\nDepends(d)", "yield is not supported", 1),
                (route + "def f():\n    yield 1", "yield is not supported", 2),
                ("def f(x=Depends(get_db())): pass", "not one that another call returns", 1),
                ("def f(x=Depends(lambda: 1)): pass", "only a top-level function", 1),
                ("def f(x=Depends(Item)): pass", "the model Item is not supported as a dependency", 1),
                ("def g():\n    def d(): pass\n    def f(x=Depends(d)): pass", "only a top-level function", 3),
                ("def f(x: int = Query(1, ge=2)): pass", "Query(ge=...) is not supported", 1),
                ("def f(x: Annotated[int, 5]): pass", "Annotated takes a type and one", 1),
                ("def f(x: Annotated[int, Query(5)]): pass", "write the default after", 1),
                ("def f(x: Annotated[int, Depends(get_db)] = 1): pass", "cannot have a default", 1),
                ("def f():\n    x: Annotated[int, Query()] = 1", "this use of Annotated", 2),
                ("XitoAPI(lifespan=1)", "lifespan is not supported", 1),
                ("app.add_middleware(1)", "app.add_middleware is not supported", 1),
                ('@app.head("/")\ndef f(): pass', "app.head is not supported", 1),
                ('@app.on_event("other")\ndef f(): pass', 'only "startup" and "shutdown"', 1),
                ('@app.get("/", tags=["a"])\ndef f(): pass', "get(tags=...) is not supported", 1),
                (route + "def f(x): pass", "the parameter x needs a type", 2),
                (route + "def f(x: dict): pass", "x: dict needs the types inside it", 2),
                (route + "def f(x: str = None): pass", "x: write Optional[str]", 2),
                ("class D:\n    def __init__(self):\n        self.x = []\n" + route + "def f(d=Depends(D)): pass",
                 "add 'x: <its type>' to the body of the class D", 3),
                (route + "def f(*x): pass", "* and ** parameters", 2),
                (route + "def f(x: int = Depends()): pass", "needs a class as the type of x", 2),
                (route + "def f() -> tuple: pass", "tuple is not supported as a response type", 1),
                ("async def d() -> Optional[int]: pass\nDepends(d)\nd()", "cannot be called directly", 3)):
            with self.subTest(text):
                self.fails(text, message, line)


if __name__ == "__main__":
    unittest.main()
