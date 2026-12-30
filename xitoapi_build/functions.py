"""Rewrites routes, parameters, return annotations and imports to what Codon accepts,
and rejects what the first version of XitoAPI leaves out."""
import ast

from .models import check_type, creation, empty, is_model, mark_base, not_json, own_init, unquoted
from .modules import FUNCTIONS, end, start

EXPORTS = {"BaseModel", "Depends", "HTMLResponse", "HTTPException", "JSON", "JSONResponse",
           "PlainTextResponse", "Query", "RedirectResponse", "Request", "Response", "XitoAPI"}
RESPONSES = {f"xitoapi.{name}" for name in EXPORTS if name.endswith("Response")}
_REPLACED = ("fastapi", "pydantic", "starlette", "uvicorn", "xito")
_ROUTES = ("get", "post", "put", "patch", "delete")


class _Type:
    """What a type annotation means. `inner` is the X of Optional[X]."""

    def __init__(self, kind, inner=None):
        self.kind, self.inner = kind, inner


class Rewriter:
    def __init__(self, app):
        self.app = app
        self.helpers = {}  # by module: the names it needs from xitoapi.params
        self.handlers = {}  # (module, function): the route's path, or None
        self.dependencies = {}  # (module, function or class): a Depends call that names it
        self.heirs = {}  # (module, class): the base class whose __init__ it inherits as a dependency
        self.wrapped = set()
        self.called = set()  # by the compiled XitoAPI, with all arguments by position
        self.used = set()  # each use of Annotated that was understood

    # Meaning of expressions

    def external(self, module, expression, at=None):
        symbol = self.app.resolve(module, expression, at)
        return symbol.external if symbol else ""

    def type_of(self, module, expression, at):
        """The _Type of an annotation, through aliases. Its kind is "" if it is not known."""
        if isinstance(expression, ast.Constant):
            if expression.value is None:
                return _Type("none")
            if isinstance(expression.value, str):
                return self.type_of(module, unquoted(expression), at)
        if isinstance(expression, ast.BinOp) and isinstance(expression.op, ast.BitOr):
            return self._union(module, _alternatives(expression), at)
        if isinstance(expression, ast.Subscript):
            name = self.external(module, expression.value, at)
            if name == "typing.Optional":
                return _Type("optional", expression.slice)
            if name == "typing.Union":
                parts = expression.slice.elts if isinstance(expression.slice, ast.Tuple) else [expression.slice]
                return self._union(module, parts, at)
            if name == "typing.Annotated":
                return self.type_of(module, expression.slice.elts[0], at)
            return _Type({"typing.List": "list", "builtins.list": "list",
                          "typing.Dict": "dict", "builtins.dict": "dict"}.get(name, ""))
        symbol = self.app.definition(self.app.resolve(module, expression, at))
        if symbol is None:
            return _Type("")
        if symbol.value is not None:
            return self.type_of(symbol.module, symbol.value, symbol.node)
        if isinstance(symbol.node, ast.ClassDef):
            return _Type("model" if is_model(self.app, symbol) else "class")
        if symbol.external in RESPONSES:
            return _Type("response")
        return _Type({"builtins.int": "scalar", "builtins.float": "scalar", "builtins.str": "scalar",
                      "builtins.bool": "scalar", "builtins.list": "bare list", "typing.List": "bare list",
                      "builtins.dict": "bare dict", "typing.Dict": "bare dict", "typing.Any": "any",
                      "xitoapi.JSON": "any", "xitoapi.Request": "request"}.get(symbol.external, ""))

    def _union(self, module, parts, at):
        others = [part for part in parts if self.type_of(module, part, at).kind != "none"]
        if len(others) == 1 and len(parts) == 2:
            return _Type("optional", others[0])
        return _Type("")

    def annotated(self, module, expression, at):
        """(type, marker) as source text plus the marker's call, or None if this is no Annotated."""
        if isinstance(expression, ast.Constant) and isinstance(expression.value, str):
            return self.annotated(module, unquoted(expression), at)
        if isinstance(expression, ast.Subscript):
            if self.external(module, expression.value, at) != "typing.Annotated":
                return None
            self.used.add(expression.value)
            parts = expression.slice.elts if isinstance(expression.slice, ast.Tuple) else [expression.slice]
            if self.annotated(module, parts[0], at):
                raise module.error(at, "Annotated inside Annotated is not supported")
            if len(parts) != 2 or not isinstance(parts[1], ast.Call) or self.marker(module, parts[1], at) is None:
                rest = ", ".join(ast.unparse(part) for part in parts[1:])
                raise module.error(at, f"Annotated takes a type and one Depends(...) or Query(...), not {rest}")
            return ast.unparse(unquoted(parts[0])), ast.unparse(parts[1]), parts[1], module
        if isinstance(expression, (ast.Name, ast.Attribute)):
            symbol = self.app.resolve(module, expression, at)
            if symbol and symbol.value is not None:
                found = self.annotated(symbol.module, symbol.value, symbol.node)
                if found:
                    text = ast.unparse(expression)
                    return text, f"{text}__marker", found[2], found[3]
        return None

    def marker(self, module, call, at=None):
        """"Depends" or "Query" if `call` is one of these."""
        name = self.external(module, call.func, at) if isinstance(call, ast.Call) else ""
        return name[8:] if name in ("xitoapi.Depends", "xitoapi.Query") else None

    def is_app(self, module, expression):
        symbol = self.app.resolve(module, expression)
        return bool(symbol and isinstance(symbol.value, ast.Call)
                    and self.external(symbol.module, symbol.value.func, symbol.node) == "xitoapi.XitoAPI")

    def helper(self, module, name):
        self.helpers.setdefault(module, {})[name] = f"{name} as _xito_{name}"
        return f"_xito_{name}"

    # Checks, before anything is changed

    def collect(self):
        for module in self.app.modules.values():
            if module.is_codon:
                continue
            for call in module.nodes(ast.Call):
                kind = self.marker(module, call)
                if kind == "Depends":
                    self._depends(module, call)
                elif kind == "Query":
                    self._query(module, call)
                elif self.external(module, call.func) == "xitoapi.XitoAPI" and (call.args or call.keywords):
                    what = call.keywords[0].arg if call.keywords else ast.unparse(call.args[0])
                    raise module.error(call, f"XitoAPI() takes no arguments: {what} is not supported")
            for node in module.nodes(ast.Attribute):
                if node.attr not in (*_ROUTES, "on_event", "run") and self.is_app(module, node.value):
                    raise module.error(node, f"{ast.unparse(node)} is not supported")
            for function in module.nodes(*FUNCTIONS):
                for decorator in function.decorator_list:
                    self._decorator(module, function, decorator)
        for module, function in [*self.handlers, *self.dependencies]:
            if isinstance(function, FUNCTIONS):
                if any(isinstance(node, (ast.Yield, ast.YieldFrom)) for node in _own_nodes(function)):
                    raise module.error(function, f"{function.name}: yield is not supported in a dependency or handler")
                if function.returns and self.type_of(module, function.returns, function).kind == "optional":
                    if (module, function) in self.handlers or isinstance(function, ast.AsyncFunctionDef):
                        self.wrapped.add((module, function))
        for module, function in self.handlers:
            self._bodies(module, function)

    def _depends(self, module, call):
        if len(call.args) > 1 or any(k.arg not in ("dependency", "use_cache") for k in call.keywords):
            raise module.error(call, "Depends takes a function or class, and use_cache")
        target = call.args[0] if call.args else next(
            (k.value for k in call.keywords if k.arg == "dependency"), None)
        if target is None:
            return
        if not isinstance(target, (ast.Name, ast.Attribute)):
            raise module.error(call, f"Depends({ast.unparse(target)}): only a top-level function or a class "
                                     "is supported, not one that another call returns")
        symbol = self.app.definition(self.app.resolve(module, target))
        if symbol and symbol.node and (self._is_own(symbol) or isinstance(symbol.node, ast.ClassDef)):
            self._dependency(module, call, symbol)

    def _is_own(self, symbol):
        """Whether this is in the app, not in an installed package."""
        return not symbol.module.installed

    def _dependency(self, module, call, symbol):
        if isinstance(symbol.node, ast.ClassDef):
            if is_model(self.app, symbol) and not (self._is_own(symbol) and symbol.module.is_codon):
                raise module.error(call, f"the model {symbol.node.name} is not supported as a dependency")
            try:
                creator, heirs = creation(self.app, symbol)
            except ValueError as reason:
                raise module.error(call, f"{symbol.node.name} is not supported as a dependency: {reason}") from None
            for heir, base in heirs:
                self.heirs[heir.module, heir.node] = base
            if creator and creator.node and self._is_own(creator):
                self.dependencies.setdefault((creator.module, creator.node), call)
            if not self._is_own(symbol):
                return
        elif not isinstance(symbol.node, FUNCTIONS) or symbol.module.scope_of(
                symbol.node.name, symbol.node) is not symbol.module.tree:
            raise module.error(call, f"{ast.unparse(call)}: only a top-level function or a class is supported")
        self.dependencies.setdefault((symbol.module, symbol.node), call)

    def _query(self, module, call):
        if len(call.args) > 1:
            raise module.error(call, "Query takes only a default and alias")
        for keyword in call.keywords:
            if keyword.arg not in ("default", "alias"):
                raise module.error(call, f"Query({keyword.arg or '**'}=...) is not supported")

    def _decorator(self, module, function, decorator):
        call = decorator if isinstance(decorator, ast.Call) else None
        target = call.func if call else decorator
        if not isinstance(target, ast.Attribute) or not self.is_app(module, target.value):
            return
        if target.attr == "on_event":
            event = call.args[0] if call and len(call.args) == 1 and not call.keywords else None
            if not isinstance(event, ast.Constant) or event.value not in ("startup", "shutdown"):
                raise module.error(decorator, 'on_event supports only "startup" and "shutdown"')
            return
        path = call.args[0] if call and call.args else None
        for keyword in call.keywords if call else []:
            if keyword.arg == "path":
                path = keyword.value
            elif keyword.arg not in ("response_model", "status_code"):
                raise module.error(decorator, f"{target.attr}({keyword.arg or '**'}=...) is not supported")
        if path is None or len(call.args) > 1:
            raise module.error(decorator, f"{target.attr} takes a path, response_model and status_code")
        self.handlers[module, function] = path.value if isinstance(path, ast.Constant) else None

    def _parameters(self, module, function):
        """(argument, default) of each parameter."""
        spec = function.args
        arguments = [*spec.posonlyargs, *spec.args]
        defaults = [None] * (len(arguments) - len(spec.defaults)) + spec.defaults
        return [*zip(arguments, defaults), *zip(spec.kwonlyargs, spec.kw_defaults)]

    def _bodies(self, module, handler):
        """Checks the parameters of a handler and of all it depends on."""
        path = self.handlers[module, handler]
        found, done = {}, set()

        def visit(module, function, skip):
            if (module, function) in done:
                return
            done.add((module, function))
            self.called.add((module, function))
            if function.args.vararg or function.args.kwarg:
                raise module.error(function, f"{function.name}: * and ** parameters are not supported")
            for argument, default in self._parameters(module, function)[skip:]:
                annotated = argument.annotation and self.annotated(module, argument.annotation, function)
                call, where = (annotated[2], annotated[3]) if annotated else (default, module)
                marker = self.marker(where, call) if call is not None else None
                if marker == "Depends":
                    target = call.args[0] if call.args else next(
                        (k.value for k in call.keywords if k.arg == "dependency"), None)
                    symbol = self.app.resolve(where, target) if target is not None else \
                        self._own_type(module, argument, function)
                    if symbol and symbol.node:
                        if target is None:
                            self._dependency(module, argument, symbol)
                        inner = symbol.node
                        if isinstance(inner, ast.ClassDef):
                            inner = next((node for node in inner.body if isinstance(node, FUNCTIONS)
                                          and node.name == "__init__"), None)
                        if inner is not None and self._is_own(symbol) and not symbol.module.is_codon:
                            visit(symbol.module, inner, int(inner is not symbol.node))
                    continue
                if argument.annotation is None:
                    raise module.error(argument, f"{function.name}: the parameter {argument.arg} needs a type")
                if annotated is None:
                    check_type(self.app, module, argument.arg, unquoted(argument.annotation), default, argument)
                reason = not_json(self.app, module, argument.annotation, function)
                if reason:
                    raise module.error(argument, f"{function.name}: the type of {argument.arg} "
                                                 f"is not supported: {reason}")
                kind = self._kind(module, argument.annotation, function)
                if marker is None and kind in ("model", "list", "dict") \
                        and f"{{{argument.arg}}}" not in (path or ""):
                    found.setdefault(argument.arg, (module, argument))
                    if len(found) > 1:
                        raise module.error(argument, f"{handler.name}: a second body parameter, {argument.arg}, "
                                                     f"is not supported; the first is {next(iter(found))}")

        visit(module, handler, 0)

    def _own_type(self, module, argument, function):
        """The class that `x: T = Depends()` creates."""
        expression = argument.annotation
        annotated = expression and self.annotated(module, expression, function)
        if annotated:
            symbol = self.app.resolve(module, expression, function)
            if symbol and symbol.value is not None:
                module, function, expression = symbol.module, symbol.node, symbol.value
            expression = expression.slice.elts[0]
        named = self.app.resolve(module, expression, function) if expression else None
        symbol = self.app.definition(named)
        if named and symbol is None:
            raise module.error(function, f"Depends() for {argument.arg}: cannot tell what {ast.unparse(expression)} "
                                         "is, because its source cannot be followed")
        if symbol is None or not isinstance(symbol.node, ast.ClassDef):
            raise module.error(function, f"Depends() without a function needs a class as the type of {argument.arg}")
        return symbol

    def _kind(self, module, expression, at):
        found = self.type_of(module, expression, at)
        return self.type_of(module, found.inner, at).kind if found.kind == "optional" else found.kind

    # Changes

    def rewrite(self):
        self.collect()
        for module in self.app.modules.values():
            if not module.is_codon:
                self._aliases(module)
        for module in self.app.modules.values():
            if module.is_codon:
                continue
            for function in module.nodes(*FUNCTIONS):
                self._function(module, function)
            for cls in module.nodes(ast.ClassDef):
                if (module, cls) in self.dependencies:
                    self._declare_fields(module, cls)
                if (module, cls) in self.heirs:
                    mark_base(module, cls, self.heirs[module, cls])
            for node in module.nodes(ast.AnnAssign):
                self._variable(module, node)
            for call in module.nodes(ast.Call):
                symbol = self.app.resolve(module, call.func)
                if symbol and (symbol.module, symbol.node) in self.wrapped:
                    raise module.error(call, f"{symbol.node.name} is a dependency or handler that returns an "
                                             "Optional, so it cannot be called directly; move its work to a "
                                             "function that both can call")
            for node in module.nodes(ast.Name, ast.Attribute):
                if node not in self.used and self.external(module, node) == "typing.Annotated":
                    raise module.error(node, "this use of Annotated is not supported; use it for a parameter, "
                                             "or as 'Name = Annotated[...]' at the top of a module")
            self._imports(module)
            if module in self.helpers:
                names = ", ".join(sorted(self.helpers[module].values()))
                module.insert(_first_statement(module), f"from xitoapi.params import {names}\r")
        return {path: module.edited() for path, module in self.app.modules.items()}

    def _aliases(self, module):
        for node in module.tree.body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:
                name = node.targets[0] if isinstance(node, ast.Assign) else node.target
                if isinstance(node.value, ast.Subscript) and isinstance(name, ast.Name):
                    found = self.annotated(module, node.value, node)
                    if found:
                        module.replace(start(node), end(node),
                                       f"{name.id} = {found[0]}\r{name.id}__marker = {found[1]}")

    def _variable(self, module, node):
        plain = ast.unparse(unquoted(node.annotation))
        if plain != ast.unparse(node.annotation):
            module.replace((node.annotation.lineno, node.annotation.col_offset), end(node.annotation), plain)

    def _function(self, module, function):
        called = (module, function) in self.called
        if called and function.args.kwonlyargs:
            self._drop_star(module, function)
        defaulted = False
        for argument, default in self._parameters(module, function):
            annotated = argument.annotation and self.annotated(module, argument.annotation, function)
            required = called or argument not in function.args.kwonlyargs
            if annotated:
                text, marker, call, where = annotated
                if self.marker(where, call) == "Query":
                    if call.args or any(k.arg == "default" for k in call.keywords):
                        raise module.error(argument, f"{argument.arg}: write the default after Annotated[...], "
                                                     "not inside its Query")
                    if default is not None:
                        marker = f"{self.helper(module, 'with_default')}({marker}, {_default(default, ast.parse(text, mode='eval'))})"
                elif default is not None:
                    raise module.error(argument, f"{argument.arg}: a Depends parameter cannot have a default")
                first = argument.annotation.lineno, argument.annotation.col_offset
                if default is None:
                    module.replace(first, end(argument.annotation), f"{text} = {marker}")
                else:
                    module.replace(first, end(argument.annotation), text)
                    module.replace((default.lineno, default.col_offset), end(default), marker)
                defaulted = True
                continue
            if argument.annotation is not None:
                plain = ast.unparse(unquoted(argument.annotation))
                if plain != ast.unparse(argument.annotation):
                    module.replace((argument.annotation.lineno, argument.annotation.col_offset),
                                   end(argument.annotation), plain)
                if default is not None and self.marker(module, default) == "Query":
                    self._query_default(module, default, unquoted(argument.annotation))
            if default is not None:
                defaulted = True
            elif defaulted and required:
                module.insert(end(argument), f" = {self.helper(module, 'Required')}()")
        self._returns(module, function)

    def _query_default(self, module, call, annotation):
        for value in [*call.args, *(k.value for k in call.keywords if k.arg == "default")]:
            if _default(value, annotation) != ast.unparse(value):
                module.replace(start(value), end(value), _default(value, annotation))

    def _declare_fields(self, module, cls):
        """Codon makes a class generic, with no type of its own, by a field that only __init__ has."""
        declared = self._declared(module, cls)
        init = own_init(cls)
        if init is None:
            return
        types = {argument.arg: argument.annotation for argument, _ in self._parameters(module, init)[1:]}
        own = init.args.args[0].arg if init.args.args else None
        lines = []
        for node in _own_nodes(init):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                if not isinstance(target, ast.Attribute) or not isinstance(target.value, ast.Name) \
                        or target.value.id != own or target.attr in declared:
                    continue
                if isinstance(node.value, ast.Name) and types.get(node.value.id) is not None:
                    annotation = types[node.value.id]
                    annotated = self.annotated(module, annotation, init)
                    kind = annotated[0] if annotated else ast.unparse(unquoted(annotation))
                elif isinstance(node.value, ast.Constant) and type(node.value.value) in (str, int, float, bool):
                    kind = type(node.value.value).__name__
                else:
                    raise module.error(node, f"add '{target.attr}: <its type>' to the body of the class {cls.name}, "
                                             "which is a dependency")
                declared.add(target.attr)
                lines.append(f"{target.attr}: {kind}\r{module.indent(cls.body[0])}")
        module.insert(start(cls.body[0]), "".join(lines))

    def _declared(self, module, cls):
        names = {node.target.id for node in cls.body
                 if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name)}
        for base in cls.bases:
            symbol = self.app.definition(self.app.resolve(module, base, cls))
            if symbol and isinstance(symbol.node, ast.ClassDef):
                names |= self._declared(symbol.module, symbol.node)
        return names

    def _drop_star(self, module, function):
        """XitoAPI calls a function by position, so "*," goes away."""
        before = *function.args.posonlyargs, *function.args.args, *function.args.defaults
        first = function.args.kwonlyargs[0]
        begin = max(map(end, before), default=(function.lineno, function.col_offset))
        module.remove_star(begin, (first.lineno, first.col_offset))

    def _returns(self, module, function):
        key = module, function
        if key in self.handlers:
            self._response_model(module, function)
        if key in self.wrapped:
            inner = self.type_of(module, function.returns, function).inner
            self._wrap(module, function, ast.unparse(unquoted(inner)))
        if function.returns is None:
            return
        if key in self.handlers or isinstance(function, ast.AsyncFunctionDef):
            module.remove_returns(function)
        elif ast.unparse(unquoted(function.returns)) != ast.unparse(function.returns):
            module.replace((function.returns.lineno, function.returns.col_offset), end(function.returns),
                           ast.unparse(unquoted(function.returns)))

    def _response_model(self, module, function):
        for decorator in function.decorator_list:
            if not (isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute)
                    and decorator.func.attr in _ROUTES and self.is_app(module, decorator.func.value)):
                continue
            given = next((k for k in decorator.keywords if k.arg == "response_model"), None)
            model = given.value if given else function.returns
            reason = model is not None and not_json(self.app, module, model, decorator)
            if reason:
                raise module.error(decorator, f"{function.name}: {ast.unparse(model)} is not supported "
                                              f"as a response type: {reason}")
            kind = self.type_of(module, model, decorator).kind if model is not None else "none"
            if kind == "optional":
                inner = self.type_of(module, self.type_of(module, model, decorator).inner, decorator).kind
                if inner not in ("model", "list", "dict", "scalar"):
                    kind = ""
            if kind in ("", "class", "request"):
                raise module.error(decorator, f"{function.name}: {ast.unparse(model)} is not supported "
                                              "as a response type")
            decorator.keywords = [k for k in decorator.keywords if k is not given]
            if kind in ("model", "list", "dict", "scalar", "optional"):
                decorator.keywords.append(ast.keyword("response_model", unquoted(model)))
            where = f"{function.name} ({module.name}:{module.line(function)})"
            decorator.keywords.append(ast.keyword("_route", ast.Constant(where)))
            module.replace_call(decorator)

    def _wrap(self, module, function, inner):
        """Codon cannot return both None and a value from an async function, but can return this."""
        maybe = f"{self.helper(module, 'Maybe')}[{inner}]"
        for node in _own_nodes(function):
            if isinstance(node, ast.Return):
                if node.value is None:
                    module.insert(end(node), f" {maybe}()")
                else:
                    module.insert((node.value.lineno, node.value.col_offset), f"{maybe}(")
                    module.insert(end(node.value), ")")
        last = function.body[-1]
        if not isinstance(last, (ast.Return, ast.Raise)):
            if module.indent(function.body[0]).strip():
                module.insert(end(last), f"; return {maybe}()")
            else:
                module.insert(end(last), f"\r{module.indent(function.body[0])}return {maybe}()")

    def _imports(self, module):
        nested = module.path.parent != self.app.root
        for node in module.nodes(ast.Import):
            lines = []
            for alias in node.names:
                self._check_import(module, node, alias.name)
                target = nested and self.app.find(module, 0, alias.name)
                if target and not alias.asname and "." in alias.name:
                    raise module.error(node, f"write this as 'from {alias.name} import ...'; Codon finds "
                                             "'import a.b' only from the app's own directory")
                lines.append(self._module_import(module, node, target, alias.asname or alias.name) if target
                             else f"import {ast.unparse(alias)}")
            if nested and any(line.startswith("from") for line in lines):
                module.replace(start(node), end(node), _lines(module, node, lines))
        for node in module.nodes(ast.ImportFrom):
            if (node.names[0].asname or "").startswith("_xito_"):
                continue
            if not node.level:
                self._check_import(module, node, node.module)
            inner = {alias.name: self.app.submodule(module, node, alias.name) for alias in node.names}
            modules = [self._module_import(module, node, inner[alias.name], alias.asname or alias.name)
                       for alias in node.names if inner[alias.name]]
            names = [(alias.name, alias.asname) for alias in node.names if not inner[alias.name]]
            if not names:
                module.replace(start(node), end(node), _lines(module, node, modules))
                continue
            target = self.app.find(module, node.level, node.module or "", node)
            changed = bool(modules)
            if node.module == "__future__":
                names, changed = [], True
            elif node.module == "typing":
                names = [name for name in names if name[0] != "Annotated"]
                changed = len(names) != len(node.names)
            elif node.module == "xitoapi":
                for name, _ in names:
                    if name not in EXPORTS and name != "*":
                        raise module.error(node, f"xitoapi has no {name}")
            elif target:
                changed = changed or nested and not node.level
                for name, asname in list(names):
                    symbol = self.app.member(target, name)
                    if symbol and symbol.value is not None and isinstance(symbol.value, ast.Subscript) \
                            and self.annotated(symbol.module, symbol.value, symbol.node):
                        names.append((f"{name}__marker", f"{asname or name}__marker"))
                        changed = True
            if not changed:
                continue
            if names:
                source = self.app.relative(module, target) if target and nested else "." * node.level + node.module
                listed = ", ".join(name + (f" as {asname}" if asname and asname != name else "")
                                   for name, asname in names)
                module.replace(start(node), end(node),
                               _lines(module, node, [*modules, f"from {source} import {listed}"]))
            else:
                module.replace(start(node), end(node), "pass")

    def _check_import(self, module, node, name):
        parts = name.split(".")
        if parts[0] in _REPLACED and not self.app.find(module, 0, name):
            raise module.error(node, f"'{name}' is not available in the compiled app; import from xitoapi")
        if parts[0] == "xitoapi" and len(parts) > 1:
            raise module.error(node, "import from xitoapi, not from its submodules")

    def _module_import(self, module, node, target, name):
        """An import of the app's module `target` as `name`, in a form that Codon has."""
        if module.path.parent == self.app.root:
            return f"import {'.'.join(self.app.dotted(target))} as {name}"
        source = self.app.relative(module, target)
        dots, last = source[:len(source) - len(source.lstrip("."))], source.lstrip(".")
        if "." in last:
            raise module.error(node, f"'{name}' is a module, which Codon cannot import here; "
                                     "import the names you need from it instead")
        return f"from {dots} import {last} as {name}"


def _default(value, annotation):
    """The source of a default inside Query. Codon gives a bare None, [] or {} there no type."""
    if isinstance(value, ast.Constant) and value.value is None:
        return "NoneType()"
    return empty(value, annotation) or ast.unparse(value)


def _lines(module, node, statements):
    """Statements in place of one, with its indent. "\\r" keeps the line numbers."""
    alone = module.indent(node).strip() == ""
    return (f"\r{module.indent(node)}" if alone else "; ").join(statements)


def _alternatives(expression):
    if isinstance(expression, ast.BinOp) and isinstance(expression.op, ast.BitOr):
        return [*_alternatives(expression.left), *_alternatives(expression.right)]
    return [expression]


def _own_nodes(function):
    """The nodes in the body of `function` without those of functions inside it."""
    waiting = list(function.body)
    while waiting:
        node = waiting.pop(0)
        yield node
        if not isinstance(node, (*FUNCTIONS, ast.Lambda, ast.ClassDef)):
            waiting[:0] = ast.iter_child_nodes(node)


def _first_statement(module):
    body = module.tree.body
    if ast.get_docstring(module.tree) is not None and len(body) > 1:
        return start(body[1])
    return start(body[0])


def rewrite_functions(app):
    return Rewriter(app).rewrite()
