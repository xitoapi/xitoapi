"""XitoAPI for development: FastAPI and Uvicorn, limited to what `xito build` compiles."""
_plain_codon = 0
if _plain_codon:  # Python skips this. Codon reads it, and stops with a message that helps.
    compile_error("build a XitoAPI app with 'xito build', not with 'codon build'")

import pathlib
import sys
import warnings

try:
    import uvicorn
    from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
    from fastapi.datastructures import DefaultPlaceholder
    from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse
    from fastapi.routing import APIRoute
    from pydantic import BaseModel
    from pydantic_core import core_schema
except ModuleNotFoundError as error:
    if error.name not in ("fastapi", "pydantic", "pydantic_core", "uvicorn"):
        raise
    raise ModuleNotFoundError(f"no module named '{error.name}', which XitoAPI apps need to run on Python. "
                              "Install it with: pip install 'xitoapi[dev]'", name=error.name) from None

from xitoapi_build import App, BuildError, rewrite

__all__ = ["BaseModel", "Depends", "HTMLResponse", "HTTPException", "JSON", "JSONResponse",
           "PlainTextResponse", "Query", "RedirectResponse", "Request", "Response", "XitoAPI"]


class JSON:
    """Marks a value of a dict with mixed values, which needs one type when compiled."""

    def __new__(cls, value=None):
        return value

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        return core_schema.any_schema()


class _EmptyResponse(Response):
    media_type = None

    def render(self, content) -> bytes:
        return b""


class _Route(APIRoute):
    def __init__(self, *args, **kwargs):
        status_code = kwargs.get("status_code")
        response_class = kwargs.get("response_class")
        if (status_code is not None and (status_code < 200 or status_code in (204, 205, 304))
                and isinstance(response_class, DefaultPlaceholder)):
            kwargs["response_class"] = _EmptyResponse
        super().__init__(*args, **kwargs)


class XitoAPI(FastAPI):
    def __init__(self):
        super().__init__(docs_url=None, redoc_url=None, openapi_url=None)
        self.router.route_class = _Route
        caller = sys._getframe(1).f_globals
        # Only for a module in the app's own directory is it known where that directory is.
        if caller.get("__file__") and not caller.get("__package__"):
            try:
                rewrite(App(caller["__file__"]))
            except BuildError as error:
                if caller["__name__"] != "__main__":
                    raise
                sys.exit(str(error))

    def on_event(self, event_type):
        with warnings.catch_warnings(action="ignore", category=DeprecationWarning):
            return super().on_event(event_type)

    def run(self, host="127.0.0.1", port=8000, workers=1):
        """Serves with reload when the file is run as a script. Uvicorn then imports the
        file, where this does nothing. Reload uses one process, so `workers` has no effect."""
        caller = sys._getframe(1).f_globals
        if caller["__name__"] != "__main__":
            return
        name = next((name for name, value in caller.items() if value is self), None)
        if name is None:
            sys.exit("app.run() works only in the file that has the app in a variable")
        file = pathlib.Path(caller["__file__"]).resolve()
        uvicorn.run(f"{file.stem}:{name}", host=host, port=port, reload=True,
                    app_dir=str(file.parent), reload_dirs=[str(file.parent)])
