from .reflection import static
from internal.types.rtti import TypeInfo
from json import JSON
from xito.requests import Request
from xito.responses import Response
from .models import BaseModel, Errors, Loc, clone, parse, read, zero
from .params import Depends, Maybe, Query, Required

class _Box:
    value: T
    T: type

    def __init__(self, value: T):
        self.value = value

class Scope:
    """What the dependencies of one request share."""
    request: Request
    response: Response
    path: List[str]  # names in the path of the route
    body: Optional[JSON]
    errors: Errors
    cache: Dict[int, cobj]  # by the type of the dependency, a _Box of its result

    def __init__(self, request: Request, path: List[str], body: Optional[JSON]):
        self.request = request
        self.response = Response(None, 0)
        self.path = path
        self.body = body
        self.errors = Errors()
        self.cache = {}

class _Found:
    """The errors of one function's own parameters, reported by where they are."""
    path: Errors
    query: Errors
    body: Errors

    def __init__(self):
        self.path = Errors()
        self.query = Errors()
        self.body = Errors()

def _is_body(T: type) -> Literal[bool]:
    if isinstance(T, Optional):
        return _is_body(T.T)
    else:
        return isinstance(T, List) or isinstance(T, Dict) or isinstance(T, BaseModel)

async def _awaited(value):
    if isinstance(value, Coroutine):
        return await _awaited(await value)
    elif isinstance(value, Maybe):
        return value.value
    elif isinstance(value, Generator) or isinstance(value, AsyncGenerator):
        compile_error("yield is not supported in a dependency or handler")
    else:
        return value

def _default(T: type, fn, i: Literal[int], loc: Loc, errors: Errors) -> T:
    if static.function.has_default(fn, i):
        given = static.function.get_default(fn, i)
        if isinstance(given, Query):
            if isinstance(given.default, NoneType):
                if isinstance(T, Optional):
                    return T()
                else:
                    compile_error("a parameter with the default None needs an Optional type")
            elif not isinstance(given.default, ellipsis):
                value: T = given.default
                return clone(value)
        elif not isinstance(given, Required):
            value: T = given
            return clone(value)
    errors.add("missing", loc, "Field required", JSON(None))
    return zero(T)

def _from_query(T: type, fn, i: Literal[int], name: str, scope: Scope, errors: Errors) -> T:
    loc = Loc(name, Loc("query"))
    if isinstance(T, List) or isinstance(T, Optional[List]):
        return _from_list(T, fn, i, name, scope, loc, errors)
    else:
        text = scope.request.query_params.get(name)
        if text is None:
            return _default(T, fn, i, loc, errors)
        return parse(T, text.__val__(), loc, errors)

def _texts(L: type, texts: List[str], loc: Loc, errors: Errors) -> L:
    if isinstance(L, Optional):
        return L(_texts(L.T, texts, loc, errors))
    else:
        return [parse(L.T, text, Loc("", loc, n), errors) for n, text in enumerate(texts)]

def _from_list(T: type, fn, i: Literal[int], name: str, scope: Scope, loc: Loc, errors: Errors) -> T:
    texts = scope.request.query_params.getlist(name)
    if len(texts) == 0:
        return _default(T, fn, i, loc, errors)
    return _texts(T, texts, loc, errors)

def _is_query(fn, i: Literal[int]) -> Literal[bool]:
    if static.function.has_default(fn, i):
        return isinstance(static.function.get_default(fn, i), Query)
    else:
        return False

def _is_depends(fn, i: Literal[int]) -> Literal[bool]:
    if static.function.has_default(fn, i):
        return isinstance(static.function.get_default(fn, i), Depends)
    else:
        return False

def _read(T: type, fn, i: Literal[int], name: str, scope: Scope, found: _Found) -> T:
    """The value of a parameter that comes from the request itself."""
    if isinstance(T, Request):
        return scope.request
    elif isinstance(T, Response):
        return scope.response
    elif _is_query(fn, i):
        given = static.function.get_default(fn, i)
        alias: str = given.alias.__val__() if given.alias is not None else name
        return _from_query(T, fn, i, alias, scope, found.query)
    elif _is_body(T):
        if scope.body is None:
            return _default(T, fn, i, Loc("body"), found.body)
        return read(T, scope.body.__val__(), Loc("body"), found.body)
    else:
        if name in scope.path:
            return parse(T, scope.request.path_params[name], Loc(name, Loc("path")), found.path)
        return _from_query(T, fn, i, name, scope, found.query)

async def _value(fn, i: Literal[int], name: str, scope: Scope, found: _Found):
    """The value of parameter i of fn."""
    T = static.function.get_type(fn, i)
    if _is_depends(fn, i):
        given = static.function.get_default(fn, i)
        if isinstance(given.dependency, NoneType):
            return _unboxed(await _solve(T, given.use_cache, scope))
        else:
            return _unboxed(await _solve(given.dependency, given.use_cache, scope))
    else:
        return _read(T, fn, i, name, scope, found)

def _report(found: _Found, scope: Scope):
    for errors in (found.path, found.query, found.body):
        scope.errors.items.extend(errors.items)

async def arguments(fn, scope: Scope):
    """The arguments to call fn with. They are not usable if `scope` got errors."""
    found = _Found()
    args = tuple(await _value(fn, i, name, scope, found) for i, name in static.enumerate(static.function.args(fn)))
    _report(found, scope)
    return args

async def result(fn, args):
    return await _awaited(fn(*args))

async def _initial(init, i: Literal[int], name: str, scope: Scope, found: _Found):
    if i == 0:
        return 0  # self, which is not used
    else:
        return await _value(init, i, name, scope, found)

def _generated(init) -> Literal[bool]:
    """Whether Codon wrote this __init__. It writes one for every class."""
    n: Literal[int] = static.len(static.function.args(init))
    return static.function.arg_kind(init, n - 1) == "var_keyword"

def _creator(cls: TypeWrap[C], C: type):
    """The class whose __init__ creates a C: C itself, or the one it inherits it from."""
    if isinstance(C, ByRef):
        # An __init__ that the class defines comes before the generated one.
        generated = tuple(None if _generated(init) else 0 for init in static.function.overloads(C, "__init__"))
        if not isinstance(generated[0], NoneType):
            return cls
        elif hasattr(C, "__xito_base__"):  # from `xito build`
            return _creator(C.__xito_base__())
        else:
            return None
    else:
        return None

async def _created(cls: TypeWrap[C], scope: Scope, run: bool, C: type):
    """An object of a class that is a dependency. Without `run`, __init__ is not called."""
    created = C.__new__()
    if isinstance(C, ByRef):
        # Codon can miss that an __init__ leaves a field unset, so none may hold old memory.
        for name, field in static.vars(created):
            setattr(created, name, zero(type(field)))
        creator = _creator(cls)
        if isinstance(creator, NoneType):
            created.__init__()  # sets the defaults, and does not compile if a field has none
        else:
            await _initialize(created, creator, scope, run)
    return created

async def _initialize(created, creator: TypeWrap[C], scope: Scope, run: bool, C: type):
    before = len(scope.errors)
    for init in static.function.overloads(C, "__init__"):
        if not _generated(init):
            found = _Found()
            args = tuple(await _initial(init, i, name, scope, found)
                         for i, name in static.enumerate(static.function.args(init)))
            _report(found, scope)
            if run and len(scope.errors) == before:
                created.__init__(*args[1:])

async def _boxed(fn, args):
    return _Box(await _awaited(fn(*args)))

async def _call(dependency, scope: Scope):
    """The _Box of a dependency's result, or a null one if `scope` got errors."""
    before = len(scope.errors)
    if isinstance(dependency, type):
        box = _Box(await _created(dependency, scope, True))
        return box if len(scope.errors) == before else zero(type(box))
    else:
        args = await arguments(dependency, scope)
        if len(scope.errors) > before:
            return zero(type(await _boxed(dependency, args)))
        return await _boxed(dependency, args)

def _unboxed(box: _Box[T], T: type) -> T:
    return box.value if box.__raw__() != cobj() else zero(T)

def _key(dependency) -> int:
    if isinstance(dependency, type):
        return _class_key(dependency)
    else:
        return TypeInfo._get(type(dependency)).id

def _class_key(cls: TypeWrap[C], C: type) -> int:
    return TypeInfo._get(C).id

async def _solve(dependency, use_cache: bool, scope: Scope):
    """As _call, but a result that this request already has is used again."""
    B = type(await _call(dependency, scope))
    key = _key(dependency)
    before = len(scope.errors)
    if use_cache and key in scope.cache:
        # FastAPI reads the parameters again, and so reports their errors again.
        await _parameters(dependency, scope)
        if len(scope.errors) > before:
            return zero(B)
        return type._force_cast(scope.cache[key], B)
    box = await _call(dependency, scope)
    if len(scope.errors) == before and key not in scope.cache:
        scope.cache[key] = box.__raw__()
    return box

async def _parameters(dependency, scope: Scope):
    if isinstance(dependency, type):
        await _created(dependency, scope, False)
    else:
        await arguments(dependency, scope)

def _class_reads_body(cls: TypeWrap[C], C: type) -> bool:
    creator = _creator(cls)
    if not isinstance(creator, NoneType):
        return _init_reads_body(creator)
    else:
        return False

def _init_reads_body(cls: TypeWrap[C], C: type) -> bool:
    for init in static.function.overloads(C, "__init__"):
        if not _generated(init):
            if reads_body(init, 1):
                return True
    return False

def _dependency_reads_body(dependency) -> bool:
    if isinstance(dependency, type):
        return _class_reads_body(dependency)
    else:
        return reads_body(dependency)

def reads_body(fn, first: Literal[int] = 0) -> bool:
    """Whether fn, or a dependency of it, has a parameter that is the body."""
    for i, name in static.enumerate(static.function.args(fn)):
        if i >= first:
            T = static.function.get_type(fn, i)
            if _is_depends(fn, i):
                given = static.function.get_default(fn, i)
                if isinstance(given.dependency, NoneType):
                    if _class_reads_body(T):
                        return True
                elif _dependency_reads_body(given.dependency):
                    return True
            elif not _is_query(fn, i) and _is_body(T):
                return True
    return False
