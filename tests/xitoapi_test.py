"""Tests XitoAPI apps as programs, and what `xito build` says when it cannot make one.

tests/fastapi_compat.py compares the same app with FastAPI."""
import ast
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import tempfile
import textwrap
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
from servers import connect, free_port, read_response, start, stop
from xito_cli import codon
from xitoapi_build.functions import EXPORTS

HEAD = """\
from typing import Annotated, Dict, List, Optional
from xitoapi import BaseModel, Depends, HTTPException, JSON, Query, Request, XitoAPI
app = XitoAPI()
"""


class Client(unittest.TestCase):
    def ask(self, method, path, body=None, kind="application/json"):
        """Returns (status, headers, body as JSON or bytes)."""
        data = body if isinstance(body, bytes) else b"" if body is None else json.dumps(body).encode()
        head = f"{method} {path} HTTP/1.1\r\nHost: x\r\nContent-Type: {kind}\r\nContent-Length: {len(data)}\r\n\r\n"
        with connect(self.port) as s, s.makefile("rb") as f:
            s.sendall(head.encode() + data)
            status, headers, answer = read_response(f, method == "HEAD")
        if headers.get("content-type") == "application/json" and answer:
            return status, headers, json.loads(answer)
        return status, headers, answer

    def get(self, path):
        status, _, body = self.ask("GET", path)
        return status, body

    def post(self, path, body=None):
        status, _, answer = self.ask("POST", path, body)
        return status, answer

    def errors(self, answer):
        self.assertEqual(answer[0], 422)
        return [(error["type"], error["loc"]) for error in answer[1]["detail"]]


class Compiled(Client):
    """tests/xitoapi_app, built by scripts/test.sh."""

    @classmethod
    def setUpClass(cls):
        cls.port = free_port()
        cls.proc = start([ROOT / "build/xitoapi_app", str(cls.port), "1"], cls.port)

    @classmethod
    def tearDownClass(cls):
        stop(cls.proc)

    def test_private_fields_never_leave(self):
        user = {"name": "a", "password": "hunter2", "key": "k"}
        for path in ("/users", "/users/all", "/users/wrapped"):
            with self.subTest(path):
                status, body = self.post(path, user)
                self.assertEqual(status, 200)
                self.assertIn('"name"', json.dumps(body))
                self.assertNotRegex(json.dumps(body), "password|hunter2|key")
        self.assertNotRegex(json.dumps(self.get("/secret")), "password|hunter2|key")

    def test_parameters(self):
        self.assertEqual(self.get("/query?s=a+b&i=1&i=2&tag=1&tag=2&%C3%A9=x"),
                         (200, "a b 2 1.0 False None x [1, 2] None 3"))
        self.assertEqual(self.get("/values/%201_0%20/1e2/yes/a%20b")[1],
                         {"i": "10", "f": "100.0", "b": "True", "s": "a b", "raw": "a b"})
        self.assertEqual(self.errors(self.get("/query?i=x&tag=1&tag=x")),
                         [("missing", ["query", "s"]), ("int_parsing", ["query", "i"]), ("int_parsing", ["query", "tag", 1])])
        self.assertEqual(self.errors(self.get("/required")), [("missing", ["query", "tag"]), ("missing", ["query", "the-n"])])

    def test_whole_numbers_past_64_bits_are_rejected(self):
        for number in (2**63, -2**63 - 1, 10**30):
            with self.subTest(number):
                self.assertEqual(self.errors(self.get(f"/query?s=a&i={number}")), [("int_parsing_size", ["query", "i"])])
                self.assertEqual(self.post("/everything", {"i": number, "f": 1, "b": True, "s": ""}),
                                 (400, {"detail": "There was an error parsing the body"}))

    def test_bodies(self):
        full = {"i": "1", "f": 2, "b": "on", "s": "é", "items": [1.0], "names": {"a": 1}, "part": {"name": "p"}, "x": 1}
        status, body = self.post("/everything", full)
        self.assertEqual((status, body["i"], body["f"], body["b"], body["items"]), (201, 1, 2.0, True, [1]))
        self.assertNotIn("x", body)
        self.assertEqual(self.errors(self.post("/everything", {"i": None, "f": "x", "b": 2, "items": [1, "y"]})),
                         [("int_type", ["body", "i"]), ("float_parsing", ["body", "f"]), ("bool_parsing", ["body", "b"]),
                          ("missing", ["body", "s"]), ("int_parsing", ["body", "items", 1])])
        self.assertEqual(self.errors(self.post("/users")), [("missing", ["body"])])
        self.assertEqual(self.errors(self.post("/users", b"{")), [("json_invalid", ["body", 1])])
        self.assertEqual(self.post("/optional"), (200, None))

    def test_defaults_are_not_shared(self):
        for _ in range(3):
            self.assertEqual(self.get("/tags"), (200, ["mine"]))
            self.assertEqual(self.post("/order", {"items": [{"name": "a"}]})[1]["items"][0]["tags"].__len__(), 1)

    def test_dependencies(self):
        self.assertEqual(self.get("/counts"), (200, [0, 1, 0]))
        self.assertEqual(self.get("/me?token=bob")[0], 200)
        status, headers, body = self.ask("GET", "/me?token=bob&size=99")
        self.assertEqual((status, headers["x-reason"], body), (400, "size", {"detail": {"size": 99, "max": 50}}))
        self.assertEqual(self.get("/maybe"), (200, True))
        self.assertEqual(self.get("/started"), (200, ["async", "sync"]))

    def test_dependencies_with_one_signature_are_kept_apart(self):
        self.assertEqual(self.get("/same-signature"), (200, ["first", "second", "first", "First", "Second"]))

    def test_errors_hide_details(self):
        for path in ("/crash", "/mismatch"):
            self.assertEqual(self.get(path), (500, b"Internal Server Error"))
        self.assertEqual(self.get("/teapot"), (418, {"detail": "I'm a Teapot"}))
        self.assertEqual(self.get("/nope"), (404, {"detail": "Not Found"}))

    def test_methods(self):
        status, headers, _ = self.ask("PUT", "/tags")
        self.assertEqual((status, headers["allow"]), (405, "GET, HEAD"))
        self.assertEqual(self.ask("HEAD", "/tags")[0], 200)
        status, headers, body = self.ask("POST", "/gone")
        self.assertEqual((status, body), (204, b""))
        self.assertNotIn("content-type", headers)
        status, headers, body = self.ask("GET", "/unchanged")
        self.assertEqual((status, body), (304, b""))
        self.assertNotIn("content-type", headers)
        status, headers, body = self.ask("GET", "/explicit-empty")
        self.assertEqual((status, headers["content-type"], headers["x-custom"], body),
                         (204, "text/plain", "yes", b""))
        status, headers, body = self.ask("GET", "/explicit-unchanged")
        self.assertEqual((status, headers["content-type"], headers["etag"], body),
                         (304, "application/vnd.test", "123", b""))

    def test_put_patch_and_delete(self):
        user = {"name": "a", "password": "hunter2"}
        self.assertEqual(self.ask("PUT", "/things/1", user)[::2], (200, {"name": "a", "email": None}))
        self.assertEqual(self.ask("PATCH", "/things/2", ["x", "y"])[::2], (202, {"x": 2, "y": 2}))
        status, headers, body = self.ask("DELETE", "/things/3")
        self.assertEqual((status, body), (204, b""))
        self.assertNotIn("content-type", headers)
        self.assertEqual(self.ask("DELETE", "/things", [user])[::2], (200, [{"name": "a", "email": None}]))
        self.assertEqual(self.errors(self.ask("PUT", "/things/x", {})[::2]),
                         [("int_parsing", ["path", "n"]), ("missing", ["body", "name"]), ("missing", ["body", "password"])])

    def test_no_docs(self):
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.assertEqual(self.get(path)[0], 404)

    def test_response_injection(self):
        head = "GET /with-headers HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
        with connect(self.port) as s:
            s.sendall(head.encode())
            raw = b""
            while chunk := s.recv(4096):
                raw += chunk
        header_block, _, body = raw.partition(b"\r\n\r\n")
        status_line, *lines = header_block.decode().split("\r\n")
        pairs = [(k.lower(), v) for line in lines for k, v in (line.split(": ", 1),)]
        self.assertIn("200 OK", status_line)
        self.assertIn(("x-dep", "from-dep"), pairs)
        self.assertIn(("x-custom", "abc"), pairs)
        cookies = [v for k, v in pairs if k == "set-cookie"]
        self.assertEqual(cookies, ["dep=v1; Path=/; SameSite=lax", "session=123; HttpOnly; Path=/; SameSite=lax"])
        self.assertEqual(json.loads(body), {"tag": "tagged"})

        status, headers, body = self.ask("POST", "/with-body-headers", {"name": "ada", "password": "secret"})
        self.assertEqual((status, headers["x-user"], body), (200, "ada", {"name": "ada", "email": None}))

        status, headers, body = self.ask("GET", "/response-direct")
        self.assertEqual((status, headers["x-direct"], body), (200, "yes", {"direct": True}))
        self.assertNotIn("x-ignored", headers)

        status, headers, body = self.ask("GET", "/response-error")
        self.assertEqual((status, body), (400, {"detail": "bad"}))
        self.assertNotIn("x-ignored", headers)

        status, headers, body = self.ask("GET", "/delete-cookie")
        self.assertEqual((status, body), (200, {"cleared": True}))
        self.assertIn('session="";', headers["set-cookie"])
        self.assertIn("Max-Age=0", headers["set-cookie"])


class Build(Client):
    path = str(ROOT)  # where Python finds packages

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name).resolve()

    def write(self, files):
        if isinstance(files, str):
            files = {"app.py": HEAD + textwrap.dedent(files)}
        for name, text in files.items():
            (self.dir / name).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / name).write_text(text, "utf-8")

    def xito(self, *args):
        done = subprocess.run([sys.executable, "-m", "xito_cli", *args], cwd=self.dir, capture_output=True,
                              env={**os.environ, "PYTHONPATH": self.path})
        return done.returncode, re.sub(r"\x1b\[[0-9;]*m", "", done.stderr.decode())

    def fails(self, files, *messages):
        self.write(files)
        code, errors = self.xito("check", "app.py")
        self.assertNotEqual(code, 0, errors)
        self.assertNotIn(".tmp", errors)
        for message in messages:
            self.assertIn(message, errors)

    def serve(self, files):
        self.write(files)
        code, errors = self.xito("build", "app.py")
        self.assertEqual(code, 0, errors)
        self.port = free_port()
        proc = start([self.dir / "build/app", str(self.port)], self.port)
        self.addCleanup(stop, proc)

    def test_plain_codon_build_fails(self):
        def compile():
            done = subprocess.run([codon(), "build", "-o", self.dir / "out", self.dir / "app.py"],
                                  cwd=self.dir, capture_output=True)
            self.assertNotEqual(done.returncode, 0)
            return done.stderr.decode()

        self.write({"app.py": "from xitoapi import XitoAPI\napp = XitoAPI()\n"})
        self.assertIn("xitoapi", compile())
        (self.dir / "xitoapi").symlink_to(ROOT / "xitoapi")
        self.assertIn("build a XitoAPI app with 'xito build', not with 'codon build'", compile())

    def test_errors_name_the_original_file_and_line(self):
        self.fails('@app.get("/")\ndef f(n: int) -> int:\n    return n + "x"\n', "app.py:6 ", "unsupported operand")
        self.fails({"app.py": "from pkg.a import app\n",
                    "pkg/a.py": HEAD + 'class A(BaseModel):\n    x: int\nclass B(A):\n    def f(self): return self.y\n'
                                       '@app.get("/")\ndef g() -> B:\n    return B(x=B(x=1).f())\n'}, "pkg/a.py:7 ", "'y'")

    def test_what_cannot_compile(self):
        route = '@app.get("/")\n'
        for text, message in {
            "def make(n: int):\n    def d() -> int: return n\n    return d\nd = make(1)\n"
            + route + "def f(n: int = Depends(d)): pass": "only a top-level function or a class",
            "class A:\n    def go(self) -> int: return 1\na = A()\n"
            + route + "def f(n: int = Depends(a.go)): pass": "error",
            "class A:\n    def __call__(self) -> int: return 1\na = A()\n"
            + route + "def f(n: int = Depends(a)): pass": "only a top-level function or a class",
            "from datetime import datetime\nclass A(BaseModel):\n    at: datetime\n"
            '@app.post("/")\ndef f(a: A): pass': "a model field or body must be a str, int, float, bool",
            route + "def f(n: Dict[str, int] = Query()): pass": "a path or query parameter must be",
            "class A:\n    n: int\nB = A\n" + route + "def f(a: B = Depends()): pass": "nothing would set its field n",
            "class A:\n    n: int\n    def __init__(self, n: int = 1):\n        if n > 1: self.n = n\n"
            + route + "def f(a: A = Depends()): pass": "field 'A.n' may be uninitialized",
            "def f(): pass\napp.get('/')(f)": "this route did not go through 'xito build'",
            '@app.post("/")\ndef f(b: dict): pass': "app.py:5: error: b: dict needs the types inside it",
        }.items():
            with self.subTest(text):
                self.fails(text, message)

    def test_dependency_classes_have_no_unset_fields(self):
        # Codon does not notice a field that __init__ reads before it sets it.
        self.serve("""\
            import sys
            from typing import ClassVar
            class Page:
                size: int
                def __init__(self, size: int = 10): self.size = size
            class Sorted(Page):
                by: str
                def __init__(self, size: int = 5, by: str = "name"):
                    super().__init__(size)
                    self.by = by
            class Same(Sorted): pass
            class Again(Same): pass
            class Defaults:
                n: int = 7
                names: List[str] = ["a"]
            class More(Defaults):
                text: str = "more"
            @app.get("/inherited")
            def h(a: Same = Depends(), b: Again = Depends(), c: Defaults = Depends(), d: More = Depends()) -> List[str]:
                return [f"{a.size} {a.by}", f"{b.size} {b.by}", f"{c.n} {c.names[0]}", f"{d.n} {d.names[0]} {d.text}"]
            class Early:
                n: int
                text: str
                def __init__(self):
                    self.n = self.n
                    self.text = self.text
            class Plain:
                LIMIT = 5
                other: ClassVar[int] = 4
                def total(self) -> int: return self.LIMIT + Plain.other
            @tuple
            class Fixed:
                n: int = 3
            @app.get("/")
            def f(page: Page = Depends(), sort: Sorted = Depends(Sorted), plain: Plain = Depends(),
                  fixed: Fixed = Depends()) -> List[int]:
                return [page.size, sort.size, len(sort.by), plain.total(), fixed.n]
            @app.get("/early")
            def g(early: Early = Depends()) -> Dict[str, str]: return {str(early.n): early.text}
            app.run(port=int(sys.argv[1]))
            """)
        self.assertEqual(self.get("/"), (200, [10, 5, 4, 9, 3]))
        self.assertEqual(self.get("/?size=2&by=x"), (200, [2, 2, 1, 9, 3]))
        self.assertEqual(self.get("/inherited?n=1"), (200, ["5 name", "5 name", "7 a", "7 a more"]))
        self.assertEqual(self.get("/inherited?size=2&by=x")[1][:2], ["2 x", "2 x"])
        self.assertEqual(self.get("/inherited?size=x")[0], 422)
        for _ in range(20):
            self.assertEqual(self.get("/early"), (200, {"0": ""}))

    def test_app_of_several_files(self):
        files = {
            "app.py": "import sys\nfrom xitoapi import XitoAPI\nimport shop.routes as routes\n"
                      "from shop.db import name\napp = XitoAPI()\n@app.get('/')\ndef f():\n"
                      "    return routes.label(name)\napp.run(port=int(sys.argv[1]))\n",
            "shop/routes.py": "from .db import name\ndef label(x: str):\n    return {'é': x + name}\n",
            "shop/db.py": "name = 'ü'\n",
        }
        self.serve(files)
        self.assertEqual(self.get("/"), (200, {"é": "üü"}))
        for name, text in files.items():
            self.assertEqual((self.dir / name).read_text("utf-8"), text)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["app.py", "build", "shop"])

    def test_base_model_from_a_package(self):
        self.path = f"{self.path}{os.pathsep}{self.dir / 'packages'}"
        self.write({
            "packages/bases-1.dist-info/METADATA": "Metadata-Version: 2.1\nName: bases\nVersion: 1\n",
            "packages/bases-1.dist-info/entry_points.txt": "[xito.packages]\nbases = bases\n",
            "packages/bases/__init__.py": "from xitoapi import BaseModel\nBase = BaseModel\n"})
        self.serve("""\
            import sys
            import bases
            from bases import BaseModel as Renamed, Base
            class A(bases.BaseModel):
                tags: List[int] = []
            class B(Renamed):
                tags: Dict[str, int] = {}
            class C(Base):
                tags: List[int] = []
            class D(C):
                more: List[int] = [1]
            @app.get("/")
            def f() -> JSON:
                a, b, c, d = A(), B(), C(), D()
                a.tags.append(1)
                b.tags[str(len(b.tags))] = 1
                c.tags.append(1)
                d.tags.append(1)
                d.more.append(1)
                return JSON([JSON(len(a.tags)), JSON(len(b.tags)), JSON(len(c.tags)), JSON(len(d.tags)), JSON(len(d.more))])
            @app.post("/")
            def g(a: A) -> A:
                a.tags.append(1)
                return a
            app.run(port=int(sys.argv[1]))
            """)
        for _ in range(3):
            self.assertEqual(self.get("/"), (200, [1, 1, 1, 1, 2]))
            self.assertEqual(self.ask("POST", "/", {})[::2], (200, {"tags": [1]}))

    def test_a_model_that_was_not_rewritten(self):
        self.path = f"{self.path}{os.pathsep}{self.dir / 'packages'}"
        self.write({
            "packages/bases-1.dist-info/METADATA": "Metadata-Version: 2.1\nName: bases\nVersion: 1\n",
            "packages/bases-1.dist-info/entry_points.txt": "[xito.packages]\nbases = bases\n",
            "packages/bases/__init__.py": "",
            "packages/bases/own.py": "from xitoapi import BaseModel\nclass Own(BaseModel):\n    n: int = 1\n"
                                     "class NS:\n    class Base(BaseModel):\n        n: int = 1\n",
            "packages/bases/either.py": "if True:\n    from .own import Own as Base\n"
                                        "else:\n    from xitoapi import BaseModel as Base\n",
            "packages/bases/twice.py": "class Base: pass\nfrom xitoapi import BaseModel as Base\n",
            "packages/bases/native.codon": "from C import puts(cobj)\nfrom xitoapi import BaseModel\n"
                                           "from .own import Own\nclass Table[T]: pass\nclass Plain: pass\n",
            "packages/bases/inside.py": "from typing import List\nfrom .either import Base\n"
                                        "class Inside(Base):\n    tags: List[int] = []\n"})
        use = "    a = {}()\n    a.tags.append(1)\n    return a.tags\n"
        tags = "    tags: List[int] = []\n"
        for module, base in (("own", "NS.Base"), ("either", "Base"), ("twice", "Base"), ("native", "BaseModel"),
                             ("native", "Own")):
            head = f"import bases.{module} as b\n"
            route = "@app.get('/')\ndef f() -> List[int]:\n"
            for text in (f"{head}class A(b.{base}):\n{tags}{route}{use.format('A')}",
                         f"{head}class M(b.{base}): pass\nclass A(M):\n{tags}{route}{use.format('A')}",
                         f"{head}class O:\n    class A(b.{base}):\n    {tags}{route}{use.format('O.A')}",
                         f"{head}{route}    class A(b.{base}):\n    {tags}{use.format('A')}"):
                with self.subTest(text):
                    self.fails(text, "this model did not go through 'xito build'", f"cannot follow b.{base} to its source")
        self.fails(f"from bases.inside import Inside\n{route}{use.format('Inside')}",
                   "inside.py:3: this model did not go through 'xito build'")

        # Codon tells that these are not models.
        self.serve("""\
            import sys
            import bases.native as b
            class Row(b.Table):
                n: int
            class Point(b.Plain):
                n: int
                def __init__(self, n: int): self.n = n
            @app.get("/")
            def f(p: Point = Depends()) -> int:
                class Local(b.Plain):
                    def __init__(self): pass
                Local()
                return p.n
            app.run(port=int(sys.argv[1]))
            """)
        self.assertEqual(self.get("/?n=4"), (200, 4))

    def test_models_of_an_installed_package(self):
        packages = self.dir / "packages"
        self.write({
            "packages/media_library-1.dist-info/METADATA": "Metadata-Version: 2.1\nName: media-library\nVersion: 1\n",
            "packages/media_library-1.dist-info/entry_points.txt": "[xito.packages]\nmedia = media_library\n",
            "packages/media_library/__init__.py": "from .models import Media, find\nfrom .schemas import Album, MediaOut\n",
            "packages/media_library/models.py": "class Media:\n    id: int\n    path: str\n"
                                                "def find(id: int): return Media(id, 'secret')\n",
            "packages/media_library/schemas.py": textwrap.dedent("""\
                from typing import List
                from xitoapi import BaseModel
                from .models import Media
                class MediaOut(BaseModel):
                    id: int
                    tags: List[str] = ["new"]
                    def double(self) -> int: return self.id * 2
                class Album(BaseModel):
                    media: List[MediaOut]
                class Bad(BaseModel):
                    media: Media
                """)})
        self.path = os.pathsep.join([str(ROOT), str(packages)])
        self.serve("""
            import sys
            from media_library import Album, MediaOut, find
            class VideoOut(MediaOut):
                seconds: int = 0
            @app.get("/media/{id}")
            def show(id: int) -> MediaOut: return MediaOut(id=find(id).id)
            @app.post("/albums")
            def albums(album: Album) -> List[MediaOut]: return album.media
            @app.post("/videos")
            def videos(video: VideoOut) -> Dict[str, int]: return {"double": video.double()}
            @app.post("/hide", response_model=MediaOut)
            def hide(video: VideoOut): return video
            if __name__ == "__main__":
                app.run(port=int(sys.argv[1]))
            """)
        self.assertEqual(self.get("/media/3"), (200, {"id": 3, "tags": ["new"]}))
        self.assertEqual(self.post("/albums", {"media": [{"id": 1}, {"id": "2", "tags": []}]}),
                         (200, [{"id": 1, "tags": ["new"]}, {"id": 2, "tags": []}]))
        self.assertEqual(self.errors(self.post("/albums", {"media": [{}]})), [("missing", ["body", "media", 0, "id"])])
        self.assertEqual(self.post("/videos", {"id": 4}), (200, {"double": 8}))
        self.assertEqual(self.post("/hide", {"id": 4, "seconds": 9}), (200, {"id": 4, "tags": ["new"]}))
        self.fails("from media_library.schemas import Bad\nfrom media_library import find\n"
                   "print(Bad(media=find(1)))\n", "schemas.py:11", "Media is not a model")

    def test_lowercase_types_and_json(self):
        self.serve("""
            import sys
            class Node(BaseModel):
                value: int
                extra: JSON
                children: list["Node"] = []
                names: dict[str, str | None] = {}
            @app.post("/")
            def f(node: Node, q: list[str] = Query([])):
                return {"count": JSON(len(node.children)), "extra": node.extra, "q": JSON(len(q))}
            @app.post("/tree")
            def g(node: Node) -> Node:
                return Node(value=1, extra=JSON("x"), children=[node])
            app.run(port=int(sys.argv[1]))
            """)
        node = {"value": 1, "extra": {"a": [1, None]}, "names": {"a": None}}
        self.assertEqual(self.post("/", {**node, "children": [node]}),
                         (200, {"count": 1, "extra": {"a": [1, None]}, "q": 0}))
        self.assertEqual(self.post("/?q=a&q=b", node)[1]["q"], 2)
        self.assertEqual(self.post("/tree", node)[1]["children"], [{**node, "children": []}])

    def test_failed_startup_stops_the_program(self):
        self.write('@app.on_event("startup")\nasync def f():\n    raise ValueError("no database")\napp.run(port=0)\n')
        self.assertEqual(self.xito("build", "app.py")[0], 0)
        done = subprocess.run([self.dir / "build/app"], capture_output=True, timeout=5)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("no database", done.stderr.decode())

    def test_shutdown_hooks_run_in_order(self):
        log = self.dir / "shutdown.log"
        self.write("""
            import asyncio
            import sys
            log_path = sys.argv[2]
            @app.on_event("shutdown")
            async def first():
                await asyncio.sleep(0.02)
                with open(log_path, "a") as f:
                    f.write("async\\n")
            @app.on_event("shutdown")
            def second():
                with open(log_path, "a") as f:
                    f.write("sync\\n")
            @app.get("/")
            def ok() -> str:
                return "ok"
            app.run(port=int(sys.argv[1]))
            """)
        code, errors = self.xito("build", "app.py")
        self.assertEqual(code, 0, errors)
        for sig in (signal.SIGINT, signal.SIGTERM):
            with self.subTest(sig=sig.name):
                if log.exists():
                    log.unlink()
                port = free_port()
                proc = start([self.dir / "build/app", str(port), str(log)], port)
                self.addCleanup(stop, proc)
                self.port = port
                self.assertEqual(self.get("/"), (200, "ok"))
                proc.send_signal(sig)
                self.assertEqual(proc.wait(timeout=5), 0)
                self.assertEqual(log.read_text().splitlines(), ["async", "sync"])

    def test_plain_xito_apps_build_as_before(self):
        self.write({"app.py": "from xito import Xito\napp = Xito()\nprint(len(app.routes))\n"})
        self.assertEqual(self.xito("build", "app.py"), (0, ""))
        self.assertEqual(subprocess.run([self.dir / "build/app"], capture_output=True).stdout, b"0\n")

    def test_xito_apps_may_have_syntax_of_codon_alone(self):
        self.write({"app.py": "from xito import Xito\nfrom C import getpid() -> i32\nfrom local import double\n"
                              "print(getpid() > 0, double(2))\n",
                    "local.py": "from C import abs(i32) -> i32 as c_abs\n"
                                "def double[T](x: T) -> T:\n    return x * int(c_abs(i32(-2)))\n"})
        self.assertEqual(self.xito("build", "app.py"), (0, ""))
        self.assertEqual(subprocess.run([self.dir / "build/app"], capture_output=True).stdout, b"True 4\n")

    def test_python_without_fastapi_says_what_to_install(self):
        # -S leaves out the installed packages.
        done = subprocess.run([sys.executable, "-S", "-c", "import xitoapi"], capture_output=True, text=True,
                              env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.assertEqual(done.returncode, 1)
        self.assertIn("pip install 'xitoapi[dev]'", done.stderr)


class Names(unittest.TestCase):
    def test_both_sides_have_the_same_names(self):
        python = ast.parse((ROOT / "xitoapi/__init__.py").read_text())
        listed = next(ast.literal_eval(node.value) for node in python.body
                      if isinstance(node, ast.Assign) and node.targets[0].id == "__all__")
        compiled = ast.parse((ROOT / "xitoapi/compiled/__init__.py").read_text())
        names = {alias.asname or alias.name for node in ast.walk(compiled)
                 if isinstance(node, ast.ImportFrom) for alias in node.names}
        self.assertEqual(set(listed), EXPORTS)
        self.assertLessEqual(EXPORTS, names)


if __name__ == "__main__":
    unittest.main()
