import json as _json
from json import JSON
from typing import Callable
from xito.applications import Xito
from xito.exceptions import HTTPException as _HTTPException
from xito.requests import Request
from xito.responses import Response
from .dependencies import Scope, arguments, reads_body, result
from .models import Errors, project, write

class HTTPException(_HTTPException):
    """Raise to answer with an error status. `detail` may be any value that JSON can hold."""
    def __init__(self, status_code: int, detail=None, headers: Optional[Dict[str, str]] = None):
        if isinstance(detail, str) or isinstance(detail, NoneType):
            super().__init__(status_code, detail, headers)
        else:
            value = write(detail)
            super().__init__(status_code, str(value), headers)
            setattr(self, "detail_json", value)  # an assignment would declare a second field

def _answer(value: JSON, status_code: int, headers: Optional[Dict[str, str]] = None) -> Response:
    text = _json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if _has_body(status_code):
        return Response(text, status_code, headers, "application/json")
    return Response(None, status_code, headers)

def _has_body(status_code: int) -> bool:
    return status_code >= 200 and status_code not in (204, 205, 304)

def _error_response(e: _HTTPException) -> Response:
    if not _has_body(e.status_code):
        return Response(None, e.status_code, e.headers)
    body = JSON.object()
    body["detail"] = e.detail_json.__val__() if e.detail_json is not None else JSON(e.detail)
    return _answer(body, e.status_code, e.headers)

def _is_json(content_type: str) -> bool:
    kind = content_type.partition(";")[0].strip().lower()
    return kind == "application/json" or (kind.startswith("application/") and kind.endswith("+json"))

def _invalid_json(e: _json.JSONDecodeError) -> Response:
    error, loc, ctx = JSON.object(), JSON.array(), JSON.object()
    loc.append("body")
    loc.append(e.pos)
    ctx["error"] = e.msg
    error["type"] = "json_invalid"
    error["loc"] = loc
    error["msg"] = "JSON decode error"
    error["input"] = JSON.object()
    error["ctx"] = ctx
    errors = Errors()
    errors.items.append(error)
    return _answer(errors.json(), 422)

class _Endpoint:
    fn: F
    path: List[str]
    status_code: int
    reads_body: bool
    M: type
    F: type

    def __init__(self, fn: F, path: List[str], status_code: int):
        self.fn = fn
        self.path = path
        self.status_code = status_code
        self.reads_body = reads_body(fn)

    def _body(self, request: Request) -> Optional[JSON]:
        raw = request._raw.body
        if not self.reads_body or len(raw) == 0:
            return None
        if not _is_json(request.headers.get("content-type", "")):
            return JSON(raw.decode())
        try:
            return _json.loads(raw.removeprefix(b"\xef\xbb\xbf").decode())
        except _json.JSONDecodeError as e:
            raise e
        except Exception:
            raise _HTTPException(400, "There was an error parsing the body")

    async def call(self, request: Request) -> Coroutine[Response]:
        body: Optional[JSON] = None
        try:
            body = self._body(request)
        except _json.JSONDecodeError as e:
            return _invalid_json(e)
        scope = Scope(request, self.path, body)
        args = await arguments(self.fn, scope)
        if len(scope.errors):
            return _answer(scope.errors.json(), 422)
        value = await result(self.fn, args)
        if isinstance(value, Response):
            return value
        else:
            status_code = scope.response.status_code if scope.response.status_code else self.status_code
            response = _answer(project(value, M), status_code)
            for name, header_value in scope.response.headers.items():
                response.headers.append(name, header_value)
            return response

class _Register:
    app: Xito
    method: str
    path: str
    status_code: int
    M: type

    def __init__(self, app: Xito, method: str, path: str, status_code: int):
        self.app = app
        self.method = method
        self.path = path
        self.status_code = status_code

    def __call__(self, fn):
        names = [part.partition("}")[0].partition(":")[0] for part in self.path.split("{")[1:]]
        self.app.add_route(self.path, _Endpoint[M, type(fn)](fn, names, self.status_code).call, [self.method])
        return fn

class _Hook:
    fn: F
    F: type

    def __init__(self, fn: F):
        self.fn = fn

    async def call(self) -> Coroutine[NoneType]:
        await result(self.fn, ())

class XitoAPI:
    _app: Xito

    def __init__(self):
        self._app = Xito()
        self._app.router.allow_first = True
        self._app.router.error_response = _error_response

    def get(self, path: str, response_model: type = NoneType, status_code: int = 200, _route: Literal[str] = ""):
        return self._register("GET", path, response_model, status_code, _route)

    def post(self, path: str, response_model: type = NoneType, status_code: int = 200, _route: Literal[str] = ""):
        return self._register("POST", path, response_model, status_code, _route)

    def put(self, path: str, response_model: type = NoneType, status_code: int = 200, _route: Literal[str] = ""):
        return self._register("PUT", path, response_model, status_code, _route)

    def patch(self, path: str, response_model: type = NoneType, status_code: int = 200, _route: Literal[str] = ""):
        return self._register("PATCH", path, response_model, status_code, _route)

    def delete(self, path: str, response_model: type = NoneType, status_code: int = 200, _route: Literal[str] = ""):
        return self._register("DELETE", path, response_model, status_code, _route)

    def _register(self, method: str, path: str, M: type, status_code: int, _route: Literal[str]):
        if _route == "":
            compile_error("this route did not go through 'xito build'")
        return _Register[M](self._app, method, path, status_code)

    def on_event(self, event: str):
        """Runs a function in each worker on "startup" or "shutdown"."""
        if event == "startup":
            hooks = self._app.on_startup
        elif event == "shutdown":
            hooks = self._app.on_shutdown
        else:
            raise ValueError('on_event supports only "startup" and "shutdown"')
        def register(fn, hooks):
            hooks.append(_Hook(fn).call)
            return fn
        return register(hooks=hooks, ...)

    def run(self, host: str = "127.0.0.1", port: int = 8000, workers: int = 1):
        """Serves until stopped. `workers=0` runs one process per CPU core."""
        self._app.run(host, port, workers)
