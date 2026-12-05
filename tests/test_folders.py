import os

import pytest

from app import folders
from app.folders import clean_path, list_folders, make_folder


@pytest.fixture
def root(tmp_path):
    """Stands in for the container's /."""
    mnt = tmp_path / "mnt"
    for folder in ("usb/Drive B", "usb/drive_a/photos", "usb/.deleted", "usb/Fotos (alt)", "public"):
        (mnt / folder).mkdir(parents=True)
    (tmp_path / "etc").mkdir()
    (mnt / "usb" / "file.txt").write_text("x")
    os.symlink("/etc", mnt / "usb" / "link")
    return str(tmp_path)


@pytest.mark.parametrize("path, clean", [
    ("/mnt", "/mnt"),
    ("/mnt/", "/mnt"),
    ("/mnt/usb/Drive B/", "/mnt/usb/Drive B"),
    ("/", "/"),
    ("/etc", "/etc"),
    ("/mntx", "/mntx"),
    ("/mnt/usb/../etc", None),
    ("/mnt/usb//x", None),
    ("mnt/usb", None),
    ("", None),
    ("/mnt/a\nb", None),
    (None, None),
])
def test_clean_path(path, clean):
    assert clean_path(path) == clean


def test_lists_only_visible_folders(root):
    answer = list_folders("/mnt/usb", root)
    assert answer == {"path": "/mnt/usb", "more": False, "can_create": False, "folders": [
        {"name": "Drive B", "usable": True},
        {"name": "drive_a", "usable": True},
        {"name": "Fotos (alt)", "usable": False},
    ]}


def test_lists_the_root(root):
    assert [f["name"] for f in list_folders("/mnt", root)["folders"]] == ["public", "usb"]
    answer = list_folders("/", root)
    assert [f["name"] for f in answer["folders"]] == ["etc", "mnt"] and not answer["can_create"]
    assert list_folders("/etc", root)["folders"] == []


@pytest.mark.parametrize("path, error", [
    ("/mnt/missing", "doesn't exist"),
    ("/mnt/usb/file.txt", "not a folder"),
    ("/mnt/usb/link", "leads outside"),
    ("/mnt/../etc", "not a valid folder"),
])
def test_list_errors(root, path, error):
    assert error in list_folders(path, root)["error"]


def test_long_lists_are_cut(root, monkeypatch):
    monkeypatch.setattr(folders, "MAX_FOLDERS", 1)
    answer = list_folders("/mnt/usb", root)
    assert len(answer["folders"]) == 1 and answer["more"]


def test_make_folder(root, monkeypatch):
    owners = []
    monkeypatch.setattr(os, "chown", lambda path, uid, gid: owners.append((os.path.basename(path), uid, gid)))
    answer = make_folder("/mnt/public", "New stuff", root)
    assert answer["path"] == "/mnt/public/New stuff" and answer["folders"] == [] and answer["can_create"]
    assert os.path.isdir(os.path.join(root, "mnt", "public", "New stuff"))
    assert owners == [("New stuff", folders.SMB_UID, folders.SMB_GID)]
    answer = make_folder("/mnt/usb/drive_a", "x", root)  # used as root there: no chown
    assert "error" not in answer and len(owners) == 1


@pytest.mark.parametrize("parent, name, error", [
    ("/mnt", "x", "directly in /mnt"),
    ("/mnt/usb", "x", "directly in /mnt/usb"),
    ("/mnt/public", "", "Folder names"),
    ("/mnt/public", ".hidden", "Folder names"),
    ("/mnt/public", "a/b", "Folder names"),
    ("/mnt/public", "..", "Folder names"),
    ("/mnt/public", "a (b)", "Folder names"),
    ("/mnt/missing", "x", "Can't create"),
    ("/mnt/usb/link", "x", "leads outside"),
    ("/mnt/../etc", "x", "not a valid folder"),
    ("/etc", "x", "only be created inside /mnt"),
    ("/", "x", "only be created inside /mnt"),
    ("/mnt/usb", None, "directly in"),
])
def test_make_folder_refuses(root, parent, name, error):
    assert error in make_folder(parent, name, root)["error"]


def test_make_folder_twice(root, monkeypatch):
    monkeypatch.setattr(os, "chown", lambda *args: None)
    make_folder("/mnt/public", "x", root)
    assert "already exists" in make_folder("/mnt/public", "x", root)["error"]


def test_no_new_folders_at_the_top(root):
    assert not list_folders("/mnt", root)["can_create"]
    assert not list_folders("/mnt/usb", root)["can_create"]
    assert not list_folders("/etc", root)["can_create"]
    assert list_folders("/mnt/usb/drive_a", root)["can_create"]
