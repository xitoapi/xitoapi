"""The modules of an app: finds them, resolves names across them, edits their source."""
import ast
import builtins
import contextlib
import importlib.util
import pathlib
import re
import sys
from dataclasses import dataclass

import xito_cli

FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
_SCOPES = (*FUNCTIONS, ast.Lambda, ast.ClassDef, ast.Module)
# Codon knows these without an import.
_TYPING = {"Any", "Callable", "Dict", "List", "Optional", "Set", "Tuple", "Union"}


class BuildError(xito_cli.BuildError):
    def __init__(self, path, line, message):
        super().__init__(f"{path}:{line}: error: {message}")
        self.path, self.line, self.message = path, line, message


@dataclass(frozen=True)
class Symbol:
    """What a name stands for: `node` in `module`, or the dotted name of something `external`."""
    module: "Module | None" = None
    node: "ast.AST | None" = None
    external: str = ""
    package: tuple = ()  # an imported module of the app

    @property
    def value(self):
        """The expression assigned to a variable, if this is one."""
        return self.node.value if isinstance(self.node, (ast.Assign, ast.AnnAssign)) else None


def start(node):
    """Where a statement starts, with its decorators."""
    decorators = getattr(node, "decorator_list", None)
    if decorators:
        first = decorators[0]
        return first.lineno, node.col_offset
    return node.lineno, node.col_offset


def end(node):
    return node.end_lineno, node.end_col_offset


class Module:
    def __init__(self, path, name, source):
        self.path = path
        self.name = name  # its path in messages
        self.source = source.replace("\r\n", "\n")
        try:
            self.tree = ast.parse(self.source)
        except SyntaxError as error:
            raise BuildError(name, error.lineno or 1, f"cannot parse: {error.msg}") from None
        # A lone "\r" ends a line for Python and Codon, but Codon does not count it.
        data = self.source.encode()
        self._starts, self._numbers = [0], [1]
        for i, byte in enumerate(data):
            if byte in b"\r\n":
                self._starts.append(i + 1)
                self._numbers.append(self._numbers[-1] + (byte == 10))
        self._data = data
        self._edits = []
        self._bindings = {}
        self._nodes = {}
        self._all = list(ast.walk(self.tree))
        self.parents = {child: node for node in self._all for child in ast.iter_child_nodes(node)}

    @property
    def is_codon(self):
        # Codon gets the .py files of a package as links that end in .codon.
        return self.path.resolve().suffix == ".codon"

    @property
    def installed(self):
        """Whether this is part of an installed package, not of the app."""
        return isinstance(self.app, Library)

    def line(self, node):
        """The line in the file as the author wrote it."""
        return self._numbers[node.lineno - 1]

    def error(self, node, message):
        return BuildError(self.name, self.line(node), message)

    def nodes(self, *kinds):
        if kinds not in self._nodes:
            self._nodes[kinds] = [node for node in self._all if isinstance(node, kinds)]
        return self._nodes[kinds]

    # Names

    def scopes(self, at):
        """The scopes that names used at `at` are looked up in, innermost first."""
        child, node, in_function = at, self.parents.get(at), False
        while node is not None:
            if isinstance(node, (*FUNCTIONS, ast.Lambda)):
                body = node.body if isinstance(node.body, list) else [node.body]
                if any(child is statement for statement in body):
                    yield node
                    in_function = True
            elif isinstance(node, ast.Module) or (
                    isinstance(node, ast.ClassDef) and not in_function and child in node.body):
                yield node
            child, node = node, self.parents.get(node)
        if isinstance(child, ast.Module) and child is at:
            yield child

    def bindings(self, scope):
        """Every place that binds each name directly in `scope`."""
        if scope in self._bindings:
            return self._bindings[scope]
        found = self._bindings[scope] = {}

        def add(name, node, alias=None):
            found.setdefault(name, []).append((node, alias))

        def visit(node, statement):
            if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
                return add(node.name, node)
            if isinstance(node, ast.Lambda):
                return
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                for alias in node.names:
                    if alias.name != "*":
                        add(alias.asname or alias.name.split(".")[0], node, alias)
            elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Store):
                simple = (isinstance(statement, ast.Assign) and node in statement.targets) or (
                    isinstance(statement, ast.AnnAssign) and node is statement.target)
                add(node.id, statement if simple else node)
            elif isinstance(node, ast.ExceptHandler) and node.name:
                add(node.name, node)
            for child in ast.iter_child_nodes(node):
                visit(child, child if isinstance(child, ast.stmt) else statement)

        if isinstance(scope, (*FUNCTIONS, ast.Lambda)):
            for node in ast.walk(scope.args):
                if isinstance(node, ast.arg):
                    add(node.arg, node)
        for node in scope.body if isinstance(scope.body, list) else []:
            visit(node, node)
        return found

    def scope_of(self, name, at):
        """The scope that binds `name` as seen from `at`, or None."""
        return next((scope for scope in self.scopes(at) if name in self.bindings(scope)), None)

    # Editing. Every edit keeps the number of "\n", so that messages show the author's lines.

    def _offset(self, position):
        return self._starts[position[0] - 1] + position[1]

    def text(self, first, last):
        return self._data[self._offset(first):self._offset(last)].decode()

    def indent(self, node):
        line = self._starts[start(node)[0] - 1]
        return self._data[line:line + node.col_offset].decode()

    def insert(self, position, text):
        self._edits.append((self._offset(position), self._offset(position), text))

    def replace(self, first, last, text):
        a, b = self._offset(first), self._offset(last)
        self._edits.append((a, b, text + "\n" * self._data.count(b"\n", a, b)))

    def replace_call(self, call):
        """Writes a changed call back, on the lines it had."""
        lines = self.text((call.lineno, call.col_offset), end(call)).count("\n")
        a, b = self._offset((call.lineno, call.col_offset)), self._offset(end(call))
        self._edits.append((a, b, ast.unparse(call)[:-1] + "\n" * lines + ")"))

    def remove_returns(self, function):
        """Removes `-> annotation`."""
        a = self._offset((function.returns.lineno, function.returns.col_offset))
        b = self._offset(end(function.returns))
        arrow = self._data.rindex(b"->", 0, a)
        for _ in range(self._data.count(b"(", arrow, a)):
            b = self._data.index(b")", b) + 1
        if self._data.count(b"\n", arrow, b):
            raise self.error(function, "write the return annotation on one line")
        self._edits.append((arrow, b, ""))

    def remove_star(self, first, last):
        """Removes the "*," between two parameters."""
        a = self._offset(first)
        star = re.compile(rb"(?:#[^\n]*|[^#*])*(\*\s*,)").match(self._data, a, self._offset(last))
        self._edits.append((*star.span(1), "\n" * star[1].count(b"\n")))

    @contextlib.contextmanager
    def all_or_nothing(self):
        """Drops the edits made inside if they end in an error."""
        count = len(self._edits)
        try:
            yield
        except BuildError:
            del self._edits[count:]
            raise

    def edited(self):
        out, at = [], 0
        for a, b, text in sorted(self._edits, key=lambda edit: edit[:2]):  # keeps insertion order
            assert a >= at, f"overlapping edits in {self.name}"
            out += [self._data[at:a].decode(), text]
            at = b
        return "".join(out) + self._data[at:].decode()


# Finds imports in any text, also in one that only Codon can parse. More matches do no harm.
_IMPORT = re.compile(r"(?:^|[;:])[ \t]*(?:from[ \t]*(\.*)[ \t]*([\w.]*)[ \t]+import\b[ \t]*(\([^)]*|[^\n;]*)"
                     r"|import[ \t]+([^\n;]*))", re.M)


def _follow(text, path, root):
    """Whether the source `text` of `path` imports XitoAPI, and the files it imports. `root` is
    where absolute imports start. It does not parse `text`, which may have syntax of Codon alone."""
    uses, files = False, []
    for dots, package, names, modules in _IMPORT.findall(text.replace("\\\n", " ")):
        base = path.parents[len(dots) - 1] if 0 < len(dots) <= len(path.parents) else root
        places = [part.split()[0].split(".") for part in modules.split(",") if part.split()]
        if not modules:
            start = package.split(".") if package else []
            places = [start, *([*start, name] for name in re.findall(r"\w+", names))]
        for place in places:
            if not dots and place and place[0] == "xitoapi":
                uses = True
                continue
            for n in range(len(place) + 1):
                target = base.joinpath(*place[:n])
                files += [found for found in (_file(target / "__init__"), n and _file(target)) if found]
    return uses, files


def uses_xitoapi(file):
    """Whether `file`, or a module of the app that it reaches, imports XitoAPI."""
    file = pathlib.Path(file).resolve()
    seen, left = set(), [file]
    while left:
        path = left.pop()
        if path in seen:
            continue
        seen.add(path)
        uses, files = _follow(path.read_text("utf-8", errors="replace"), path, file.parent)
        if uses:
            return True
        left += files
    return False


class App:
    """The modules that `file` reaches by import. `sources` replaces the text of files,
    `shown` is the directory in messages, and `library` has the installed packages."""

    _outside = ("xito", "xitoapi")

    def __init__(self, file, sources=None, shown=None, library=None):
        self.file = pathlib.Path(file).resolve()
        self.root = self.file.parent
        self.shown = pathlib.Path(file).parent if shown is None else shown
        self._sources = sources or {}
        self.library = library
        self.modules = {}
        self._load(self.file)

    def _name(self, path):
        return self.shown / path.relative_to(self.root)

    def _read(self, path):
        name = self._name(path)
        source = self._sources.get(path)
        if source is None:
            try:
                source = path.read_text("utf-8")
            except UnicodeDecodeError:
                raise BuildError(name, 1, "not UTF-8") from None
        module = Module(path, name, source)
        module.app = self
        return module

    def _load(self, path):
        if path in self.modules:
            return
        module = self.modules[path] = self._read(path)
        for node in module.nodes(ast.Import):
            for alias in node.names:
                target = self.find(module, 0, alias.name)
                if target:
                    self._load(target)
        for node in module.nodes(ast.ImportFrom):
            inner = [self.submodule(module, node, alias.name) for alias in node.names]
            for target in inner:
                if target:
                    self._load(target)
            if not all(inner):
                target = self.find(module, node.level, node.module or "", node)
                if target:
                    self._load(target)

    def submodule(self, module, node, name):
        """The file of `name` in `from package import name` if that is a module of the app."""
        dotted = f"{node.module}.{name}" if node.module else name
        if name == "*" or not node.level and dotted.split(".")[0] in self._outside:
            return None
        place = self._place(module, node.level, node.module or "", node)
        package = _file(place / "__init__")
        if package:
            self._load(package)
            if name in self.modules[package].bindings(self.modules[package].tree):
                return None
        return _file(place / name / "__init__") or _file(place / name)

    def find(self, module, level, name, node=None):
        """The file of an imported module, or None if it is not part of the app."""
        parts = name.split(".") if name else []
        if level == 0 and parts[0] in self._outside:
            return None
        place = self._place(module, level, name, node)
        found = _file(place / "__init__") or _file(place)
        if found:
            return found
        if level:
            raise module.error(node, f"no module named '{'.' * level}{name}'")
        return None

    def _place(self, module, level, name, node):
        """Where an imported module is, without its suffix."""
        base = self.root
        if level:
            base = module.path.parent
            for _ in range(level - 1):
                base = base.parent
            if base != self.root and self.root not in base.parents:
                raise module.error(node, "import from outside the app's directory")
        return base.joinpath(*name.split(".")) if name else base

    def resolve(self, module, expression, at=None):
        """The symbol that a name or `a.b` stands for, or None if that is unclear."""
        if module.app is not self:
            return module.app.resolve(module, expression, at)
        return self._resolve(module, expression, at or expression, frozenset())

    def definition(self, symbol):
        """`symbol`, or what it stands for in an installed package. None if that cannot be followed."""
        if symbol is None or not symbol.external or is_library(symbol):
            return symbol
        return self.library.lookup(symbol.external) if self.library else None

    def _resolve(self, module, expression, at, seen):
        if isinstance(expression, ast.Name):
            scope = module.scope_of(expression.id, at)
            if scope is not None:
                return self._bound(module, scope, expression.id, seen)
            return self._starred(module, expression.id, seen)
        if isinstance(expression, ast.Attribute):
            owner = self._resolve(module, expression.value, at, seen)
            if owner is None:
                return None
            if owner.external:
                return Symbol(external=f"{owner.external}.{expression.attr}")
            if owner.package:
                return self._member(owner.package, expression.attr, seen)
        return None

    def _bound(self, module, scope, name, seen):
        key = module, scope, name
        bindings = module.bindings(scope).get(name, [])
        if key in seen:
            return None
        seen = seen | {key}
        found = {self._binding(module, name, node, alias, seen) for node, alias in bindings}
        return found.pop() if len(found) == 1 else None

    def _binding(self, module, name, node, alias, seen):
        if isinstance(node, ast.Import):
            dotted = alias.name if alias.asname else alias.name.split(".")[0]
            inside = self.find(module, 0, alias.name)
            return Symbol(package=tuple(dotted.split("."))) if inside else Symbol(external=dotted)
        if isinstance(node, ast.ImportFrom):
            inner = self.submodule(module, node, alias.name)
            if inner:
                return Symbol(package=self.dotted(inner))
            target = self.find(module, node.level, node.module or "", node)
            if target is None:
                return Symbol(external=f"{node.module}.{alias.name}")
            return self._global(self._module(target), alias.name, seen)
        symbol = Symbol(module, node)
        if isinstance(symbol.value, (ast.Name, ast.Attribute)):
            return self._resolve(module, symbol.value, node, seen)
        return symbol

    def _module(self, path):
        return self.modules[path]

    def member(self, path, name):
        """The symbol of a global name in the module at `path`."""
        return self._global(self.modules[path], name, frozenset())

    def _global(self, module, name, seen):
        if name in module.bindings(module.tree):
            return self._bound(module, module.tree, name, seen)
        return self._starred(module, name, seen)

    def _member(self, package, name, seen):
        inner = self.find(None, 0, ".".join((*package, name)))
        if inner in self.modules:
            return Symbol(package=(*package, name))
        path = self.find(None, 0, ".".join(package))
        return self._global(self.modules[path], name, seen) if path in self.modules else None

    def _starred(self, module, name, seen):
        for node in module.nodes(ast.ImportFrom):
            if node.names[0].name == "*" and (module, node) not in seen:
                target = self.find(module, node.level, node.module, node)
                if target is None:
                    dotted = f"{node.module}.{name}"
                    found = self.library.lookup(dotted) if self.library else None
                    if found and not found.external:
                        return Symbol(external=dotted)
                else:
                    found = self._global(self._module(target), name, seen | {(module, node)})
                if found and not found.external.startswith("builtins."):
                    return found
        if name in _TYPING:
            return Symbol(external=f"typing.{name}")
        return Symbol(external=f"builtins.{name}") if hasattr(builtins, name) else None

    def dotted(self, path):
        """The dotted name of the module at `path`, split."""
        parts = path.relative_to(self.root).with_suffix("").parts
        return parts[:-1] if parts[-1] == "__init__" else parts

    def relative(self, module, target):
        """`target` as `module` can import it. Codon finds "a.b" only from the app's directory."""
        parts = self.dotted(target)
        here = module.path.parent.relative_to(self.root).parts
        common = 0
        while common < len(here) and common < len(parts) - 1 and here[common] == parts[common]:
            common += 1
        return "." * (len(here) - common + 1) + ".".join(parts[common:])


class Library(App):
    """The installed packages in the directory that Codon imports from. It loads only the files
    that are asked for, and never changes them."""

    _outside = ("xitoapi",)

    def __init__(self, root):
        self.root = self.shown = pathlib.Path(root)
        self._sources = {}
        self.library = self
        self.modules = {}
        self._found = {}
        self.unsupported = {}  # by (module, class) of a model: the reason, or None

    def _name(self, path):
        return path.resolve()

    def _load(self, path):
        if path not in self.modules:
            self.modules[path] = self._read(path)

    def _module(self, path):
        self._load(path)
        return self.modules[path]

    def reached(self, app):
        """The modules that `app` imports, directly or not, if one of them uses XitoAPI."""
        uses, seen, left = False, {}, []
        for module in app.modules.values():
            files = _follow(module.source, module.path, self.root)[1]
            left += [file for file in files if self.root in file.parents]
        while left:
            path = left.pop()
            if path not in seen:
                seen[path] = None
                found, files = _follow(path.read_text("utf-8", errors="replace"), path, self.root)
                uses = uses or found
                left += files
        modules = []
        for path in seen if uses else ():
            try:
                modules.append(self._module(path))
            except (BuildError, ValueError):  # such as syntax that only Codon has
                pass
        return modules

    def relative(self, module, target):
        parts = self.dotted(target)
        same = module.app is self and self.dotted(module.path)[:1] == parts[:1]
        return super().relative(module, target) if same else ".".join(parts)

    def resolve(self, module, expression, at=None):
        try:
            return super().resolve(module, expression, at)
        except (BuildError, ValueError):  # such as syntax that only Codon has
            return None

    def lookup(self, dotted):
        """What `dotted` stands for, or None if its source is not here or cannot be followed."""
        if dotted not in self._found:
            try:
                self._found[dotted] = self._lookup(*dotted.split("."))
            except (BuildError, ValueError):
                self._found[dotted] = None
        return self._found[dotted]

    def _lookup(self, package, *names):
        symbol = Symbol(package=(package,))
        for name in names:
            if symbol.external:
                symbol = Symbol(external=f"{symbol.external}.{name}")
            else:
                symbol = self._member(symbol.package, name, frozenset()) if symbol.package else None
            if symbol is None:
                return None
        return None if symbol.external and not is_library(symbol) else symbol

    def _member(self, package, name, seen):
        path = self.find(None, 0, ".".join(package))
        found = self._global(self._module(path), name, seen) if path else None
        if found and found.external != f"builtins.{name}":
            return found
        inner = (*package, name)
        if self.find(None, 0, ".".join(inner)) or self.root.joinpath(*inner).is_dir():
            return Symbol(package=inner)
        return None


class Installed(Library):
    """The packages that Python would import, for an app that runs without a build. `root` is an
    empty directory for links to them."""

    def _place(self, module, level, name, node):
        top = name.split(".")[0]
        link = self.root / top
        if not level and top and not link.is_symlink():
            try:
                spec = importlib.util.find_spec(top)
            except ValueError:  # such as __main__
                spec = None
            if spec and spec.submodule_search_locations:
                link.symlink_to(pathlib.Path(list(spec.submodule_search_locations)[0]).resolve())
        return super()._place(module, level, name, node)


def _file(place):
    """The file of a module. Codon prefers its own suffix too."""
    for suffix in (".codon", ".py"):
        path = place.with_name(place.name + suffix)
        if path.is_file():
            return path
    return None


def is_library(symbol):
    """Whether this comes from Python, Codon or XitoAPI, none of which have models of their own."""
    top = symbol.external.split(".")[0]
    return top in ("builtins", "xitoapi") or top in sys.stdlib_module_names
