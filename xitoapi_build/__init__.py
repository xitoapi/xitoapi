"""Turns an XitoAPI app into source that Codon compiles, with every line where it was."""
import pathlib

from xito_cli import link

from .functions import rewrite_functions
from .models import flatten
from .modules import App, BuildError, Library, uses_xitoapi

__all__ = ["App", "BuildError", "Library", "prepare", "rewrite"]


def rewrite(app):
    """The new source of each module of `app`, by path."""
    flat = flatten(app)
    return rewrite_functions(App(app.file, flat, shown=app.shown, library=app.library))


def prepare(file, tmp, library):
    """What `xito build` calls. xito_cli.build describes the arguments and the result."""
    if not uses_xitoapi(file):
        return None
    app = App(file, library=Library(library))
    link(library, "xitoapi", pathlib.Path(__file__).resolve().parent.parent / "xitoapi" / "compiled")
    (library / "xito_build_required.codon").touch()
    names = []
    for path, source in rewrite(app).items():
        copy = tmp / "app" / path.relative_to(app.root)
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(source.encode())
        names.append((copy, app.modules[path].name))
    return tmp / "app" / app.file.name, names
