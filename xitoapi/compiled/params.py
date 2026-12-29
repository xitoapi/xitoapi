def _inside(name: Literal[str]) -> Literal[str]:
    if name[0] == "(":
        return name[1:-1]
    else:
        return _inside(name[1:])

def _unbound(args: Literal[str]) -> Literal[bool]:
    if args == "" or args == "...":
        return True
    elif args[0:4] == "...,":
        return _unbound(args[4:])
    else:
        return False

class Depends:
    dependency: F
    use_cache: bool
    F: type

    def __init__(self, dependency: F = NoneType(), use_cache: bool = True):
        if not isinstance(dependency, NoneType) and not isinstance(dependency, type):
            # Results are cached by the type of the function, which only a function
            # that holds no values has to itself.
            if not hasattr(F, "__fn_name__") and not _unbound(_inside(F.__name__)):
                compile_error("Depends() takes only a top-level function or a class")
        self.dependency = dependency
        self.use_cache = use_cache

class Query:
    default: D
    alias: Optional[str]
    D: type

    def __init__(self, default: D = ..., alias: Optional[str] = None):
        self.default = default
        self.alias = alias

# `xito build` writes the rest where Python's form has no equal in Codon.

class Required:
    """The default of a parameter without one that follows a parameter with one."""
    def __init__(self):
        pass

def with_default(query: Query, default):
    return Query(default, query.alias)

class Maybe:
    """The result of an async function that returns None or a value."""
    value: Optional[T]
    T: type

    def __init__(self):
        self.value = None

    def __init__(self, value: Optional[T]):
        self.value = value
