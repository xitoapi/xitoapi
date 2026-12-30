from .reflection import static
from json import JSON

class Loc:
    """Where a value is in the request. Only an error makes it JSON."""
    parent: Optional[Loc]
    key: str
    index: int  # -1 for a key

    def __init__(self, key: str, parent: Optional[Loc] = None, index: int = -1):
        self.parent = parent
        self.key = key
        self.index = index

    def json(self) -> JSON:
        out = self.parent.__val__().json() if self.parent is not None else JSON.array()
        out.append(JSON(self.key) if self.index < 0 else JSON(self.index))
        return out

class Errors:
    items: List[JSON]

    def __init__(self):
        self.items = []

    def __len__(self) -> int:
        return len(self.items)

    def add(self, kind: str, loc: Loc, msg: str, input: JSON):
        error = JSON.object()
        error["type"] = kind
        error["loc"] = loc.json()
        error["msg"] = msg
        error["input"] = input
        self.items.append(error)

    def json(self) -> JSON:
        items = JSON.array()
        for item in self.items:
            items.append(item)
        out = JSON.object()
        out["detail"] = items
        return out

class BaseModel:
    def __init__(self, *args, **kwargs):
        # Only the __init__ that Codon writes for a subclass calls this one. `xito build` writes another.
        compile_error("this model did not go through 'xito build', which could not follow its base class")

    def __xito_model__(self): pass

    def model_dump(self: S, S: type) -> JSON:
        return write(self)

@llvm
def zero(T: type) -> T:
    """Stands for a value that could not be read. Nothing may use it."""
    ret {=T} zeroinitializer

def clone(value: T, T: type) -> T:
    if isinstance(T, Optional):
        if value is None:
            return value
        return T(clone(value.__val__()))
    elif isinstance(T, List):
        return [clone(item) for item in value]
    elif isinstance(T, Dict):
        return {key: clone(item) for key, item in value.items()}
    elif isinstance(T, BaseModel):
        out = T.__new__()
        for name, item in static.vars(value):
            setattr(out, name, clone(item))
        return out
    else:
        return value

def own(value: T, T: type) -> T:
    """What a model keeps of a value: its own lists and dicts, but the same models."""
    if isinstance(T, Optional):
        if value is None:
            return value
        return T(own(value.__val__()))
    elif isinstance(T, List):
        return [own(item) for item in value]
    elif isinstance(T, Dict):
        return {key: own(item) for key, item in value.items()}
    else:
        return value

@overload
def own(value: T, shared: T, T: type) -> T:
    return clone(value) if _same(value, shared) else own(value)

def _same(a: T, b: T, T: type) -> bool:
    if isinstance(T, Optional):
        if a is None or b is None:
            return a is None and b is None
        return _same(a.__val__(), b.__val__())
    elif isinstance(T, BaseModel) or isinstance(T, List) or isinstance(T, Dict):
        return a.__raw__() == b.__raw__()
    else:
        return False

_SPACES = " \t\n\r\v\f\x1c\x1d\x1e\x1f\x85\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a\u2028\u2029\u202f\u205f\u3000"

def _digits(text: str) -> Optional[str]:
    """`text` without single underscores between digits, or None if others are in it."""
    if "_" not in text:
        return text
    for i in range(len(text)):
        if text[i] == "_":
            if i == 0 or i + 1 == len(text) or not _is_digit(text[i - 1]) or not _is_digit(text[i + 1]):
                return None
    return text.replace("_", "")

def _is_digit(c: str) -> bool:
    return "0" <= c <= "9"

def _int(source: str, loc: Loc, errors: Errors) -> int:
    whole, dot, zeros = source.strip(_SPACES).partition(".")
    valid = not len(dot) or (len(zeros) > 0 and all(c == "0" for c in zeros))
    digits = whole[1:] if whole.startswith("-") or whole.startswith("+") else whole
    plain = _digits(digits)
    if valid and plain is not None and len(plain.__val__()) and all(_is_digit(c) for c in plain.__val__()):
        try:
            return int("-" + plain.__val__() if whole.startswith("-") else plain.__val__())
        except OverflowError:
            errors.add("int_parsing_size", loc, "Unable to parse input string as an integer, exceeded maximum size", JSON(source))
            return 0
    errors.add("int_parsing", loc, "Input should be a valid integer, unable to parse string as an integer", JSON(source))
    return 0

def _float(source: str, loc: Loc, errors: Errors) -> float:
    plain = _digits(source.strip(_SPACES))
    if plain is not None and "x" not in plain.__val__().lower() and "(" not in plain.__val__():
        try:
            return float(plain.__val__())
        except ValueError:
            pass
    errors.add("float_parsing", loc, "Input should be a valid number, unable to parse string as a number", JSON(source))
    return 0.0

def _bool(source: str, loc: Loc, errors: Errors) -> bool:
    text = source.lower()
    if text in ("true", "1", "on", "yes", "t", "y"):
        return True
    if text not in ("false", "0", "off", "no", "f", "n"):
        errors.add("bool_parsing", loc, "Input should be a valid boolean, unable to interpret input", JSON(source))
    return False

def parse(T: type, source: str, loc: Loc, errors: Errors) -> T:
    """Text from a path, a query or a JSON string as a `T`, converted as Pydantic does."""
    if isinstance(T, Optional):
        return T(parse(T.T, source, loc, errors))
    elif isinstance(T, str):
        return source
    elif isinstance(T, bool):
        return _bool(source, loc, errors)
    elif isinstance(T, int):
        return _int(source, loc, errors)
    elif isinstance(T, float):
        return _float(source, loc, errors)
    else:
        compile_error("a path or query parameter must be a str, int, float or bool, or with Query() a List of these")

def _whole(number: float) -> bool:
    return -9223372036854775808.0 <= number < 9223372036854775808.0 and float(int(number)) == number

def _read_int(value: JSON, loc: Loc, errors: Errors) -> int:
    if value.is_str():
        return _int(value.as_str(), loc, errors)
    if value.is_bool():
        return int(value.as_bool())
    if value.kind == "int":
        return value.as_int()
    if value.is_number():
        number = value.as_float()
        if _whole(number):
            return int(number)
        if number - number != 0.0:
            errors.add("finite_number", loc, "Input should be a finite number", value)
        elif abs(number) >= 9223372036854775808.0:
            errors.add("int_parsing_size", loc, "Unable to parse input string as an integer, exceeded maximum size", value)
        else:
            errors.add("int_from_float", loc, "Input should be a valid integer, got a number with a fractional part", value)
        return 0
    errors.add("int_type", loc, "Input should be a valid integer", value)
    return 0

def _read_bool(value: JSON, loc: Loc, errors: Errors) -> bool:
    if value.is_bool():
        return value.as_bool()
    if value.is_str():
        return _bool(value.as_str(), loc, errors)
    if value.is_number() and (value.kind == "int" or _whole(value.as_float())):
        number = value.as_float()
        if number != 0.0 and number != 1.0:
            errors.add("bool_parsing", loc, "Input should be a valid boolean, unable to interpret input", value)
        return number == 1.0
    errors.add("bool_type", loc, "Input should be a valid boolean", value)
    return False


def read(T: type, value: JSON, loc: Loc, errors: Errors) -> T:
    """A JSON value as a `T`, converted as Pydantic does."""
    if isinstance(T, Optional):
        if value.is_null():
            return T()
        return T(read(T.T, value, loc, errors))
    elif isinstance(T, JSON):
        return value
    elif isinstance(T, bool):
        return _read_bool(value, loc, errors)
    elif isinstance(T, int):
        return _read_int(value, loc, errors)
    elif isinstance(T, float):
        if value.is_number():
            return value.as_float()
        if value.is_bool():
            return float(int(value.as_bool()))
        if value.is_str():
            return _float(value.as_str(), loc, errors)
        errors.add("float_type", loc, "Input should be a valid number", value)
        return 0.0
    elif isinstance(T, str):
        if value.is_str():
            return value.as_str()
        errors.add("string_type", loc, "Input should be a valid string", value)
        return ""
    elif isinstance(T, List):
        items = T()
        if value.is_array():
            for item in value.values():
                items.append(read(T.T, item, Loc("", loc, len(items)), errors))
        else:
            errors.add("list_type", loc, "Input should be a valid list", value)
        return items
    elif isinstance(T, Dict):
        found = T()
        if value.is_object():
            for name, item in value.items():
                at = Loc(name, loc)
                key = parse(T.K, name, Loc("[key]", at), errors)
                found[key] = read(T.V, item, at, errors)
        else:
            errors.add("dict_type", loc, "Input should be a valid dictionary", value)
        return found
    elif isinstance(T, BaseModel):
        if not hasattr(T, "__xito__"):
            compile_error("this model did not go through 'xito build'")
        model = T.__new__()
        if value.is_object():
            for name, field in static.vars(model):
                setattr(model, name, _read_field(T, name, type(field), value, loc, errors))
        else:
            errors.add("model_attributes_type", loc, "Input should be a valid dictionary or object to extract fields from", value)
        return model
    else:
        compile_error("a model field or body must be a str, int, float, bool, JSON, model, or an Optional, List or Dict of these")

def _read_field(T: type, name: Literal[str], F: type, value: JSON, loc: Loc, errors: Errors) -> F:
    # __xito__ has the parameters of __init__, which Codon does not show as it adds its own __init__.
    if name in value:
        return read(F, value[name], Loc(name, loc), errors)
    for i, key in static.enumerate(static.function.args(T.__xito__)):
        if static.function.has_default(T.__xito__, i) and isinstance(static.function.get_type(T.__xito__, i), F):
            if key == name:
                default: F = static.function.get_default(T.__xito__, i)
                return clone(default)
    errors.add("missing", Loc(name, loc), "Field required", value)
    return zero(F)

def write(value: T, finite: bool = False, T: type) -> JSON:
    """A value as JSON. With `finite`, NaN and infinity become null."""
    if isinstance(T, JSON):
        return value
    elif isinstance(T, Optional):
        if value is None:
            return JSON(None)
        return write(value.__val__(), finite)
    elif isinstance(T, float):
        if finite and value - value != 0.0:
            return JSON(None)
        return JSON(value)
    elif isinstance(T, NoneType) or isinstance(T, bool) or isinstance(T, int) or isinstance(T, str):
        return JSON(value)
    elif isinstance(T, BaseModel):
        out = JSON.object()
        for name, item in static.vars(value):
            out[name] = write(item, finite)
        return out
    elif isinstance(T, Dict):
        out = JSON.object()
        for key, item in value.items():
            if not isinstance(key, str) and not isinstance(key, int):
                compile_error("the keys of a Dict in a response must be str or int")
            out[str(key)] = write(item, finite)
        return out
    elif isinstance(T, List) or isinstance(T, Tuple):
        out = JSON.array()
        for item in value:
            out.append(write(item, finite))
        return out
    else:
        compile_error("a response must be a str, int, float, bool, None, JSON, model, or an Optional, List, Dict or Tuple of these")

def project(value: V, M: type, V: type) -> JSON:
    """`value` with only the fields of the response model."""
    if isinstance(M, NoneType):
        return write(value)
    elif isinstance(V, M):
        return write(value, True)
    else:
        errors = Errors()
        out = read(M, write(value), Loc("response"), errors)
        if len(errors):
            raise ValueError(f"the response does not fit its response_model: {errors.items[0]}")
        return write(out, True)
