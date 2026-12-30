"""Flattens model inheritance and gives each model an `__init__`.

Codon reads the wrong field when a subclass is passed where its base is expected,
so a model that inherits a model gets a copy of its fields and methods instead.
"""
import ast
import copy
import symtable

from .modules import FUNCTIONS, BuildError, Symbol, end, is_library, start

# A package can also import it from the module that defines it.
BASE_MODELS = {"xitoapi.BaseModel", "xitoapi.models.BaseModel"}


def _name(base):
    return base.value if isinstance(base, ast.Subscript) else base


def is_model(app, symbol, below=()):
    """Whether this is BaseModel or a class that inherits it, in the app or in an installed
    package. None if that is unclear."""
    symbol = app.definition(symbol)
    if symbol is None or symbol in below:
        return None
    if symbol.external:
        return symbol.external in BASE_MODELS
    if not isinstance(symbol.node, ast.ClassDef):
        return None
    found = [is_model(app, app.resolve(symbol.module, _name(base), symbol.node), (*below, symbol))
             for base in symbol.node.bases]
    return True if True in found else None if None in found else False


def _from_package(app, module, base, at):
    """Whether a name without a known meaning can come from `from package import *`."""
    return isinstance(base, ast.Name) and module.scope_of(base.id, at) is None and any(
        node.names[0].name == "*" and app.find(module, node.level, node.module or "", node) is None
        and not is_library(Symbol(external=node.module)) for node in module.nodes(ast.ImportFrom))


def lineage(app, module, cls, below=()):
    """The (module, class) pairs from the model nearest to BaseModel down to `cls`.

    None if `cls` is not known to be a model.
    """
    if (module, cls) in below:
        raise module.error(cls, f"class {cls.name} inherits itself")
    found = None
    for base in cls.bases:
        name = _name(base)
        symbol = app.resolve(module, name, cls)
        meaning = app.definition(symbol)
        if meaning and meaning.external in BASE_MODELS:
            found = []
            continue
        if meaning and isinstance(meaning.node, ast.ClassDef):
            if not meaning.module.installed or is_model(app, meaning):
                found = lineage(app, meaning.module, meaning.node, (*below, (module, cls))) or found
        elif symbol and symbol.external:
            continue
        elif symbol or not _from_package(app, module, name, cls):
            raise module.error(cls, f"cannot tell what the base class {ast.unparse(base)} of {cls.name} is")
    if found is None:
        return None
    if len(cls.bases) > 1:
        raise module.error(cls, f"model {cls.name} can have only one base class")
    return [*found, (module, cls)]


def not_json(app, module, annotation, at, seen=()):
    """Why a value of this type cannot be JSON, if a class from an installed package is the reason."""
    annotation = unquoted(annotation)
    owners = {part.value for part in ast.walk(annotation) if isinstance(part, ast.Attribute)}
    for part in ast.walk(annotation):
        if part in owners or not isinstance(part, (ast.Name, ast.Attribute)):
            continue
        symbol = app.resolve(module, part, at)
        if symbol is None or symbol.package or symbol in seen:
            continue
        name, symbol = ast.unparse(part), app.definition(symbol)
        if symbol is None:
            return f"cannot tell what {name} is, because its source cannot be followed"
        if symbol.value is not None:
            reason = not_json(app, symbol.module, symbol.value, symbol.node, (*seen, symbol))
            if reason:
                return reason
        elif isinstance(symbol.node, ast.ClassDef):
            model = is_model(app, symbol)
            if model is None:
                return f"cannot tell whether {name} is a model, because the source of a base class cannot be followed"
            if model and symbol.module.installed:
                reason = _unsupported(app, symbol)
                if reason:
                    return reason
            if not model and _is_installed(app, symbol):
                return f"{name} is not a model, which is a class that inherits BaseModel"
    return None


def _is_installed(app, symbol, below=()):
    """Whether this class, or one it inherits, comes from an installed package."""
    if symbol is None or symbol in below or not isinstance(symbol.node, ast.ClassDef):
        return False
    return symbol.module.installed or any(
        _is_installed(app, app.definition(app.resolve(symbol.module, _name(base), symbol.node)), (*below, symbol))
        for base in symbol.node.bases)


def _unsupported(app, symbol):
    """Why this model of an installed package cannot be compiled, or None."""
    known, key = symbol.module.app.unsupported, (symbol.module, symbol.node)
    if key not in known:
        known[key] = None  # for a model that has itself in a field
        try:
            for module, cls in lineage(app, *key):
                _Model(app, module, cls)
        except BuildError as error:
            known[key] = f"{error.path}:{error.line}: {error.message}"
    return known[key]


def own_init(cls):
    return next((node for node in cls.body if isinstance(node, FUNCTIONS) and node.name == "__init__"), None)


def _fields(cls):
    """The fields that a class declares: whether each has a default."""
    return {node.target.id: node.value is not None for node in cls.body
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)
            and ast.unparse(_name(node.annotation)).split(".")[-1] not in ("type", "ClassVar", "Literal")}


def _decorated(cls, name):
    return any(ast.unparse(node.func if isinstance(node, ast.Call) else node).split(".")[-1] == name
               for node in cls.decorator_list)


def _parents(app, symbol, below=()):
    """The base classes that have fields or an __init__, also through their own bases."""
    parents = []
    for base in symbol.node.bases:
        parent = app.definition(app.resolve(symbol.module, _name(base), symbol.node))
        if parent is None or not parent.external and not isinstance(parent.node, ast.ClassDef):
            raise ValueError(f"cannot tell what its base class {ast.unparse(base)} is, so it needs an __init__")
        if parent.external or parent in below:
            continue
        if own_init(parent.node) or _fields(parent.node) or _parents(app, parent, (*below, symbol)):
            parents.append((base, parent))
    return parents


def creation(app, symbol):
    """How Depends can create an object of this class without leaving a field unset.

    Returns the class whose __init__ runs, or None if there is none, and a (class, base) pair
    for each class that inherits that __init__. Raises ValueError with the reason if it cannot.
    """
    first, heirs, fields = symbol.node, [], {}
    if symbol.external or own_init(first) or _decorated(first, "tuple"):
        return symbol, []
    add = f"Add an __init__ to {first.name}"
    while not own_init(symbol.node):
        fields = _fields(symbol.node) | fields
        if _decorated(symbol.node, "dataclass") and fields:
            raise ValueError(f"{symbol.node.name} is a dataclass, so a request would not set its field "
                             f"{next(iter(fields))}. {add} that sets every field")
        parents = _parents(app, symbol)
        if len(parents) > 1:
            raise ValueError(f"it inherits fields or an __init__ from more than one class. {add}")
        if not parents:
            unset = next((name for name, default in fields.items() if not default), None)
            if unset:
                raise ValueError(f"it has no __init__, so nothing would set its field {unset}. "
                                 f"{add} that sets every field")
            return None, []
        base, parent = parents[0]
        heirs.append((symbol, base))
        symbol = parent
    name, init = symbol.node.name, own_init(symbol.node)
    if fields:
        raise ValueError(f"the __init__ that it inherits from {name} would not set its field "
                         f"{next(iter(fields))}. {add} that calls super().__init__(...) and sets it")
    if [ast.unparse(init.args)] == [ast.unparse(argument) for argument in init.args.args]:  # only self
        return symbol, []
    for heir, base in heirs:
        if heir.module.installed or heir.module.is_codon or ast.unparse(base) == heir.node.name \
                or not isinstance(heir.module.parents[heir.node], ast.Module):
            raise ValueError(f"a request would not set the parameters of the __init__ that {heir.node.name} "
                             f"inherits from {name}. {add} that calls super().__init__(...)")
    return symbol, heirs


def mark_base(module, cls, base):
    """Tells the compiled code whose __init__ this class inherits, which Codon does not show."""
    one_line, inner = _body_indent(module, cls)
    if one_line:
        module.insert(start(cls.body[0]), f"\r{inner}")
    module.insert(end(cls.body[-1]), f"\r{inner}def __xito_base__(): return {ast.unparse(base)}")


class _Model:
    """What one class adds: its fields and methods."""

    def __init__(self, app, module, cls):
        self.fields, self.methods = {}, {}
        if module.is_codon:
            raise module.error(cls, f"define the model {cls.name} in a .py file; .codon files are not rewritten")
        if cls.keywords:
            raise module.error(cls, f"model {cls.name}: class arguments are not supported")
        if cls.decorator_list:
            raise module.error(cls, f"model {cls.name}: decorators are not supported")
        if getattr(cls, "type_params", None):
            raise module.error(cls, f"model {cls.name}: generic models are not supported")
        for node in cls.body:
            if isinstance(node, ast.Pass) or isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                continue
            if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                self._field(app, module, cls, node)
            elif isinstance(node, FUNCTIONS):
                self._method(app, module, cls, node)
            else:
                what = ast.unparse(node).split("\n")[0]
                raise module.error(node, f"model {cls.name}: '{what}' is not supported; "
                                         "a model holds fields with a type, and methods")

    def _field(self, app, module, cls, node):
        name = node.target.id
        if name == "model_config" or name.startswith("_"):
            raise module.error(node, f"model {cls.name}: the field name {name} is not supported")
        annotation = unquoted(node.annotation)
        for part in ast.walk(annotation):
            symbol = app.resolve(module, part, node) if isinstance(part, (ast.Name, ast.Attribute)) else None
            if symbol and symbol.external in ("typing.ClassVar", "typing.Annotated"):
                raise module.error(node, f"model {cls.name}: {ast.unparse(part)} is not supported in a field")
        check_type(app, module, name, annotation, node.value, node)
        reason = not_json(app, module, annotation, node)
        if reason:
            raise module.error(node, f"model {cls.name}: the type of {name} is not supported: {reason}")
        self.fields[name] = node

    def _method(self, app, module, cls, node):
        for decorator in node.decorator_list:
            symbol = app.resolve(module, decorator)
            if not symbol or symbol.external not in ("builtins.property", "builtins.staticmethod",
                                                     "builtins.classmethod"):
                raise module.error(node, f"model {cls.name}: @{ast.unparse(decorator)} is not supported")
        if node.name in ("__init__", "__new__"):
            raise module.error(node, f"model {cls.name}: {node.name} is not supported")
        self.methods[node.name] = node


def unquoted(annotation):
    """The annotation without quotes around types, which Codon does not read."""

    class Unquote(ast.NodeTransformer):
        def visit_Constant(self, node):
            if isinstance(node.value, str):
                try:
                    return self.visit(ast.parse(node.value, mode="eval").body)
                except SyntaxError:
                    pass
            return node

        def visit_Subscript(self, node):
            if ast.unparse(node.value).split(".")[-1] in ("Literal", "Annotated"):
                return node
            return self.generic_visit(node)

    return Unquote().visit(copy.deepcopy(annotation))


def check_type(app, module, name, annotation, default, at):
    """Rejects what Pydantic accepts but has no single type in Codon."""
    inside = {part.value for part in ast.walk(annotation) if isinstance(part, ast.Subscript)}
    for part in ast.walk(annotation):
        if part in inside or not isinstance(part, (ast.Name, ast.Attribute)):
            continue
        kind = (getattr(app.resolve(module, part, at), "external", None) or "").rpartition(".")
        if kind[0] in ("builtins", "typing") and kind[2] in ("dict", "Dict", "list", "List"):
            example = "Dict[str, int], or JSON for any value" if kind[2].lower() == "dict" else \
                "List[int], or List[JSON] for any values"
            raise module.error(at, f"{name}: {ast.unparse(part)} needs the types inside it, such as {example}")
    if isinstance(default, ast.Constant) and default.value is None:
        meaning = app.resolve(module, annotation, at) if isinstance(annotation, ast.Name) else None
        if meaning and meaning.external in ("builtins.int", "builtins.float", "builtins.str", "builtins.bool"):
            raise module.error(at, f"{name}: write Optional[{annotation.id}] for a value that can be None")


def _code(module, node):
    text = ast.unparse(node)
    if any("\n" in ast.unparse(part) for part in ast.walk(node) if isinstance(part, (ast.JoinedStr, ast.Constant))):
        raise module.error(node, "write line breaks in this text as \\n; a model that inherits it needs a copy")
    return text


def _free_names(node):
    """The names that `node` takes from the scope it is defined in, and all others in it."""
    free, bound = set(), set()

    def visit(table):
        for symbol in table.get_symbols():
            if symbol.is_global() or table.get_type() == "module" and symbol.is_referenced():
                free.add(symbol.get_name())
            elif symbol.is_local():
                bound.add(symbol.get_name())
        for child in table.get_children():
            visit(child)

    visit(symtable.symtable(ast.unparse(node), "<model>", "exec"))
    if isinstance(node, FUNCTIONS):
        bound.discard(node.name)
    return free, bound


class _Copy:
    """Moves code from a base class's module into the module of `cls`."""

    def __init__(self, app, module, cls):
        self.app, self.module, self.cls = app, module, cls
        self.imports = {}

    def _means(self, name, meaning):
        """Whether `name` stands for `meaning` at the class that gets the copy."""
        ours = self.app.resolve(self.module, ast.Name(name), self.cls)
        return ours == meaning or ours is not None and self.app.definition(ours) == meaning

    def _alias(self, source, base, name):
        """The name to use for what `name` means at `base`."""
        theirs, ours = source.scope_of(name, base), self.module.scope_of(name, self.cls)
        if source is self.module:
            if theirs is not ours:
                raise self.module.error(self.cls, f"{self.cls.name} is defined where '{name}' "
                                                  f"does not mean the same as in {base.name}")
            return name
        meaning = self.app.resolve(source, ast.Name(name), base)
        if theirs is None and (meaning is None or is_library(meaning)):
            if ours is None:
                return name
            if self._means(name, meaning):
                return name
            raise self.module.error(self.cls, f"'{name}' does not mean the same here as in {base.name}")
        if theirs is not None and not isinstance(theirs, ast.Module):
            raise self.module.error(self.cls, f"{base.name} uses '{name}', which is defined inside a function")
        if meaning and self._means(name, meaning):
            return name
        alias = "_xito_" + "_".join(source.path.relative_to(source.app.root).with_suffix("").parts) + f"_{name}"
        origin = source.bindings(source.tree).get(name, [])
        if len(origin) == 1 and isinstance(origin[0][0], ast.Import) and meaning \
                and (meaning.external or source.installed):
            if not origin[0][1].asname and "." in origin[0][1].name:
                raise self.module.error(self.cls, f"{base.name} uses '{name}'; "
                                                  f"import it as 'import {origin[0][1].name} as ...'")
            text = f"import {origin[0][1].name} as {alias}"
        elif len(origin) == 1 and isinstance(origin[0][0], ast.ImportFrom) and meaning and meaning.external:
            owner, _, original = meaning.external.rpartition(".")
            text = f"from {owner} import {original} as {alias}"
        else:
            text = f"from {source.app.relative(self.module, source.path)} import {name} as {alias}"
        self.imports[alias] = text
        return alias

    def copy(self, node, source, base):
        node = copy.deepcopy(node)
        free, bound = _free_names(node)
        renamed = {name: self._alias(source, base, name) for name in sorted(free)}
        for name, alias in renamed.items():
            if name != alias and name in bound:
                raise source.error(base, f"{base.name}: '{name}' is both a local and a global name in "
                                         f"code that {self.cls.name} inherits")
        for part in ast.walk(node):
            if isinstance(part, ast.Name) and part.id in renamed:
                part.id = renamed[part.id]
        return node


def empty(node, annotation):
    """An empty list or dict default with its type, which Codon loses in another module."""
    kinds = {ast.List: ("List", "list"), ast.Dict: ("Dict", "dict")}.get(type(node))
    if kinds and not (node.elts if isinstance(node, ast.List) else node.keys):
        for part in ast.walk(annotation):
            if isinstance(part, ast.Subscript) and ast.unparse(part.value).split(".")[-1] in kinds:
                return f"{ast.unparse(part)}()"
    return None


def _is_scalar(node):
    """Whether a default can stay in the signature."""
    return not any(isinstance(part, (ast.Call, ast.Name, ast.List, ast.Dict, ast.ListComp, ast.DictComp))
                   for part in ast.walk(node))


def _check_method(module, cls, node):
    for part in ast.walk(node):
        if isinstance(part, ast.Name) and part.id in ("super", "__class__"):
            raise module.error(part, f"model {cls.name}: {part.id} is not supported")


def _body_indent(module, cls):
    """Whether the body of `cls` starts on the line of its name, and the indent for its lines."""
    first = cls.body[0]
    one_line = first.lineno == cls.lineno or not module.indent(first).isspace()
    return one_line, module.indent(cls) + "    " if one_line else module.indent(first)


def _flatten(app, module, cls, chain, imported):
    """`imported` has the lines already added to the module. Codon loses a name imported twice."""
    models = [(m, c, _Model(app, m, c)) for m, c in chain]
    own = models[-1][2]
    copier = _Copy(app, module, cls)
    fields, methods = {}, {}
    for source, base, model in models:
        for name, node in model.fields.items():
            fields[name] = source, base, node
        for name, node in model.methods.items():
            methods[name] = source, base, node
            _check_method(source, base, node)
    for name in fields.keys() & methods.keys():
        raise module.error(cls, f"model {cls.name}: {name} is both a field and a method")
    inherited = {name for _, _, model in models[:-1] for name in model.fields}

    if len(chain) > 1:
        copier.imports["_xito_BaseModel"] = "from xitoapi import BaseModel as _xito_BaseModel"
        base = cls.bases[0]
        module.replace((base.lineno, base.col_offset), end(base), "_xito_BaseModel")

    outer = module.indent(cls)
    first, last = cls.body[0], cls.body[-1]
    one_line, inner = _body_indent(module, cls)
    at_module_level = module.scope_of(cls.name, cls) is module.tree and isinstance(
        module.parents[cls], ast.Module)

    before, added, parameters, body = [], [], [], []
    for name, (source, base, node) in fields.items():
        annotation = ast.unparse(copier.copy(unquoted(node.annotation), source, base))
        if name in inherited:
            added.append(f"{name}: {annotation}")
        parameter = f"{name}: {annotation}"
        value = f"_xito_own({name})"
        if node.value is not None:
            typed = copier.copy(unquoted(node.annotation), source, base)
            typed_empty = empty(node.value, typed)
            default = typed_empty or _code(source, copier.copy(node.value, source, base))
            if not typed_empty and at_module_level and not _is_scalar(node.value):
                shared = f"_xito_{cls.name}_{name}"
                before.append(f"{shared}: {annotation} = {default}")
                default, value = shared, f"_xito_own({name}, {shared})"
            parameter += f" = {default}"
        parameters.append(parameter)
        body.append(f"self.{name} = {value}")
    for name, node in own.fields.items():
        text = "pass" if name in inherited else f"{name}: {ast.unparse(unquoted(node.annotation))}"
        module.replace((node.lineno, node.col_offset), end(node), text)

    signature = ", ".join(["self", "*", *parameters] if parameters else ["self"])
    made = [f"def __init__({signature}):", *(f"    {line}" for line in body or ["pass"]),
            f"def __xito__({signature}): pass"]
    for name, (source, base, node) in methods.items():
        if name not in own.methods:
            node = copier.copy(node, source, base)
            if ast.get_docstring(node, clean=False) is not None:
                node.body = node.body[1:] or [ast.Pass()]
            made += _code(source, node).split("\n")
    if fields:
        copier.imports["_xito_own"] = "from xitoapi.models import own as _xito_own"

    imports = [line for line in copier.imports.values() if line not in imported]
    if at_module_level:
        imported.update(imports)
    lines = [*imports, *before]
    module.insert(start(cls), "".join(f"{line}\r{outer}" for line in lines))
    head = "".join(f"{line}\r{inner}" for line in added)
    module.insert(start(first), (f"\r{inner}" if one_line else "") + head)
    module.insert(end(last), "".join(f"\r{inner}{line}" for line in made))


def _check_isinstance(app, module, bases):
    for call in module.nodes(ast.Call):
        if isinstance(call.func, ast.Name) and call.func.id in ("isinstance", "issubclass") and len(call.args) == 2:
            kinds = call.args[1].elts if isinstance(call.args[1], ast.Tuple) else [call.args[1]]
            for kind in kinds:
                symbol = app.definition(app.resolve(module, kind))
                if symbol and (symbol.module, symbol.node) in bases:
                    raise module.error(call, f"{call.func.id} with {symbol.node.name}: compiled models "
                                             "do not inherit, so this would be False for its subclasses")


def _models(app):
    """(module, class, its lineage) of each model in the app."""
    found = ((module, cls, lineage(app, module, cls))
             for module in app.modules.values() for cls in module.nodes(ast.ClassDef))
    return [model for model in found if model[2]]


def _bases(models):
    return {base for _, _, chain in models for base in chain[:-1]}


def flatten(app):
    """The new source of each module that has models."""
    models = _models(app)
    bases = _bases(models)
    for module in app.modules.values():
        _check_isinstance(app, module, bases)
    imported = {module: set() for module, _, _ in models}
    for module, cls, chain in models:
        _flatten(app, module, cls, chain, imported[module])
    guarded = [module for module in app.modules.values() if not module.is_codon and _guard(app, module)]
    return {module.path: module.edited() for module in [*imported, *guarded]}


def _guard(app, module):
    """Makes it an error if Codon finds that a class is a model where this build could not tell.
    Such a class would share the lists and dicts in its defaults. Returns whether there was one."""
    unclear = [cls for cls in module.nodes(ast.ClassDef) if is_model(app, Symbol(module, cls)) is None]
    for cls in sorted(unclear, key=lambda cls: -cls.col_offset):  # an inner class can end where its owner ends
        bases = ", ".join(ast.unparse(base) for base in cls.bases)
        outer, name = cls, cls.name
        while isinstance(module.parents[outer], ast.ClassDef):
            outer = module.parents[outer]
            name = f"{outer.name}.{name}"
        message = f"{module.name}:{module.line(cls)}: this model did not go through 'xito build', which cannot " \
                  f"follow {bases} to its source; inherit BaseModel from xitoapi, or a class that inherits it"
        module.insert(end(outer), f"\r{module.indent(outer)}if hasattr({name}, '__xito_model__'): "
                                  f"compile_error({ast.unparse(ast.Constant(message))})")
    return bool(unclear)


def flatten_packages(app):
    """(module, new source) of each module with models in the installed packages that the app uses."""
    library = app.library
    reached = library.reached(app)
    models, changed = [], {}
    for module in reached:
        imported = set()
        for cls in module.nodes(ast.ClassDef):
            if not is_model(library, Symbol(module, cls)):
                continue
            changed[module] = None
            try:
                with module.all_or_nothing():
                    chain = lineage(library, module, cls)
                    _flatten(library, module, cls, chain, imported)
                models.append((module, cls, chain))
            except BuildError as error:
                _forbid(module, cls, error)
        if _guard(library, module):
            changed[module] = None
    bases = _bases([*models, *_models(app)])
    for module in reached:
        _check_isinstance(library, module, bases)
    return [(module, module.edited()) for module in changed]


def _forbid(module, cls, error):
    """Makes it an error to create this model, which the app may never do."""
    if any(isinstance(node, FUNCTIONS) and node.name == "__init__" for node in cls.body):
        return
    one_line, inner = _body_indent(module, cls)
    if one_line:
        module.insert(start(cls.body[0]), f"\r{inner}")
    message = ast.unparse(ast.Constant(f"{error.path}:{error.line}: {error.message}"))
    module.insert(end(cls.body[-1]), f"\r{inner}def __init__(self, *args, **kwargs): compile_error({message})")
