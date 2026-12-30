"""Turns an XitoAPI app into source that Codon compiles, with every line where it was."""
import os
import pathlib
import shutil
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


def _copy(library, name):
    """Replaces the links to the source files of a package with copies, and returns (copy,
    original) pairs. All of them, because Codon follows a link: a file that stays one would
    import the original of its neighbors."""
    package = library / name
    files = [pathlib.Path(folder, file) for folder, _, names in os.walk(package, followlinks=True) for file in names]
    originals = {file: file.resolve() for file in files or [package]}
    if package.is_symlink():
        package.unlink()
    else:
        shutil.rmtree(package)
    copies = []
    for file, original in originals.items():
        file.parent.mkdir(parents=True, exist_ok=True)
        if original.suffix in (".py", ".codon"):
            shutil.copyfile(original, file)
            copies.append((file, original))
        else:
            file.symlink_to(original)
    return copies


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
    changed = flatten_packages(app)
    for name in {module.path.relative_to(library).parts[0] for module, _ in changed}:
        names += _copy(library, name)
    for module, source in changed:
        module.path.write_bytes(source.encode())
    return tmp / "app" / app.file.name, names
