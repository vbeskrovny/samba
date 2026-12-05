"""Folder browsing and creation for the GUI, run in the samba container.

Folders are listed only when asked, so idle USB disks are not woken up.
"""

import os

from .smbconf import ROOT_OWNED
from .store import _allowed, is_inside

ROOT = "/"
# The host folders are mounted here. Anywhere else a new folder would only
# live inside the container and be lost when it is recreated.
DATA = "/mnt"
MAX_FOLDERS = 1000
SMB_UID, SMB_GID = 100, 101
# Mount points live here: a folder created directly inside would land on the
# system disk instead of a shared drive.
NO_NEW_FOLDERS = (DATA, ROOT_OWNED)


def usable_name(name: str) -> bool:
    """A folder whose name can be part of a share path."""
    return bool(name) and name == name.strip() and name not in (".", "..") and _allowed(name, " ._-")


def clean_path(path: str) -> str | None:
    """The path if it is a plain absolute path, else None."""
    if not isinstance(path, str) or not path.startswith("/"):
        return None
    path = path.rstrip("/") or "/"
    if path == ROOT:
        return path
    parts = path.split("/")
    if parts[0] != "" or not all(usable_name(part) for part in parts[1:]):
        return None
    return path


def can_create_in(clean: str) -> bool:
    return is_inside(clean, DATA) and clean not in NO_NEW_FOLDERS


def _real(clean: str, root: str) -> str | None:
    """Where `clean` is on disk, or None if it leads outside the root (tests use a temporary root)."""
    real = os.path.join(root, clean.lstrip("/"))
    real_root = os.path.realpath(root)
    if real_root != "/" and not is_inside(os.path.realpath(real), real_root):
        return None
    return real


def list_folders(path: str, root: str = ROOT) -> dict:
    """Folders directly inside `path`; hidden ones and symlinks are left out."""
    clean = clean_path(path)
    if clean is None:
        return {"path": path, "error": "This is not a valid folder path."}
    real = _real(clean, root)
    if real is None:
        return {"path": clean, "error": "This folder leads outside the folders that can be browsed."}
    try:
        with os.scandir(real) as entries:
            names = [
                entry.name for entry in entries
                if not entry.name.startswith(".") and entry.is_dir(follow_symlinks=False)
            ]
    except FileNotFoundError:
        return {"path": clean, "error": "This folder doesn't exist."}
    except NotADirectoryError:
        return {"path": clean, "error": "This is not a folder."}
    except OSError as error:
        return {"path": clean, "error": f"Can't open this folder: {error.strerror}."}
    names.sort(key=str.casefold)
    folders = [{"name": name, "usable": usable_name(name)} for name in names[:MAX_FOLDERS]]
    return {"path": clean, "folders": folders, "more": len(names) > MAX_FOLDERS, "can_create": can_create_in(clean)}


def make_folder(parent: str, name: str, root: str = ROOT) -> dict:
    """Create a folder and return its (empty) listing."""
    clean = clean_path(parent)
    if clean is None:
        return {"error": "This is not a valid folder path."}
    if not can_create_in(clean):
        if not is_inside(clean, DATA):
            return {"error": f"New folders can only be created inside {DATA}: elsewhere they are lost when the container is recreated."}
        return {"error": f"Folders can't be created directly in {clean}. Open a drive or folder first."}
    if not isinstance(name, str) or not usable_name(name) or name.startswith("."):
        return {"error": "Folder names use letters, digits, spaces and . _ - and don't start with a dot."}
    real = _real(clean, root)
    if real is None:
        return {"error": "This folder leads outside the folders that can be browsed."}
    target = os.path.join(real, name)
    try:
        os.mkdir(target, 0o770)
        # The USB drives are used as root; everywhere else Samba writes as smbuser.
        if not is_inside(clean, ROOT_OWNED):
            os.chown(target, SMB_UID, SMB_GID)
            os.chmod(target, 0o770)
    except FileExistsError:
        return {"error": f"{name} already exists."}
    except OSError as error:
        return {"error": f"Can't create the folder: {error.strerror}."}
    return list_folders(f"{clean}/{name}", root)
