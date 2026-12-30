"""Turns an XitoAPI app into source that Codon compiles, with every line where it was."""
import pathlib
import tempfile

from xito_cli import link

from .functions import rewrite_functions
from .models import flatten, flatten_packages
from .modules import App, BuildError, Installed, Library, uses_xitoapi

__all__ = ["App", "BuildError", "Library", "check", "prepare", "rewrite"]


def rewrite(app):
    """The new source of each module of `app`, by path."""
    flat = flatten(app)
    return rewrite_functions(App(app.file, flat, shown=app.shown, library=app.library))


def check(file):
    """Raises a BuildError for what `xito build` would reject, for an app that runs on Python."""
    with tempfile.TemporaryDirectory() as tmp:
        rewrite(App(file, library=Installed(pathlib.Path(tmp).resolve())))


def _replace(library, path, source):
    """Puts a changed copy where Codon finds the file of a package. What is there is a link to
    the installed file, or in a linked directory, so writing to it would change the package."""
    for folder in reversed(path.relative_to(library).parents):
        place = library / folder
        if place.is_symlink():
            target = place.resolve()
            place.unlink()
            place.mkdir()
            for item in target.iterdir():
                (place / item.name).symlink_to(item)
    path.unlink()
    path.write_bytes(source.encode())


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
    for module, source in flatten_packages(app):
        _replace(library, module.path, source)
        names.append((module.path, module.name))
    return tmp / "app" / app.file.name, names
