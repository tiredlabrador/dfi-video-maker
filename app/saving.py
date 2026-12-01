"""
Saving finished videos straight into a folder on this Mac (the week's folder in
Google Drive, say), rather than downloading a zip and unpacking it there.
"""
from __future__ import annotations

import os
import shutil


class SaveError(ValueError):
    """Something a person needs to fix. Shown on the page."""


class FilesExist(SaveError):
    """Some of the names are taken already: ask before replacing them."""
    def __init__(self, names: list[str]):
        self.names = names
        super().__init__("Already in that folder: " + ", ".join(names))


def save_files(folder, files: list[tuple[str, str]], replace: bool = False) -> list[str]:
    """Copy each (path, name) into `folder`: all of them, or none. Returns the names."""
    if not isinstance(folder, str) or not os.path.isabs(folder) or not os.path.isdir(folder):
        raise SaveError("That folder can't be found. Is the drive connected? Choose it again.")
    names = [os.path.basename(name) for _, name in files]
    if len({n.lower() for n in names}) != len(names):
        raise SaveError("Two of those videos have the same name.")
    taken = [n for n in names if os.path.lexists(os.path.join(folder, n))]
    if taken and not replace:
        raise FilesExist(taken)
    partials = []
    try:
        # Copied whole under another name first, so a half-copied video never shows up.
        for (path, _), name in zip(files, names):
            partials.append(os.path.join(folder, f".{name}.part"))
            shutil.copyfile(path, partials[-1])
        for partial, name in zip(partials, names):
            os.replace(partial, os.path.join(folder, name))
    except OSError as exc:
        print("Couldn't save:", exc, flush=True)          # the detail, in the Terminal window
        raise SaveError("Those couldn't be saved there. Is there space, and can you write to that folder?")
    finally:
        for partial in partials:
            if os.path.exists(partial):
                os.remove(partial)
    return names
