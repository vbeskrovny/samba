import os

import pytest

from app.smbconf import render, render_share
from app.store import Settings, Share
from app.sync import folder_problem, lost_access

KNOWN = {"a", "b"}


def test_share_without_known_users_is_off():
    for users in ({}, {"deleted": "write"}):
        text = render_share(Share("s", "/mnt/s", users=users), KNOWN)
        assert "available = no" in text and "valid users" not in text


def test_render_access():
    text = render_share(Share("s", "/mnt/s", users={"a": "write", "b": "read"}), KNOWN)
    assert "valid users = a b\n" in text and "write list = a\n" in text and "read only = yes" in text
    text = render_share(Share("s", "/mnt/s", guest="write"), KNOWN)
    assert "guest ok = yes" in text and "read only = no" in text and "available" not in text


def test_root_only_for_usb():
    text = render([Share("u", "/mnt/usb/x", users={"a": "read"}), Share("v", "/mnt/usbx", guest="read")], KNOWN)
    assert text.count("force user = root") == 1


@pytest.mark.parametrize("old, new, lost", [
    ({"guest": "read"}, {"guest": "read", "comment": "x"}, set()),
    ({"guest": "read"}, {"guest": "write"}, set()),
    ({"guest": "write"}, {"guest": "read"}, {"*"}),
    ({"guest": "read"}, {"users": {"a": "write"}}, {"*"}),
    ({"users": {"a": "read"}}, {"users": {"a": "read", "b": "read"}}, set()),
    ({"users": {"a": "read", "b": "read"}}, {"users": {"a": "read"}}, {"b"}),
    ({"users": {"a": "write"}}, {"users": {"a": "read"}}, {"a"}),
    ({"users": {"a": "write"}}, {"guest": "read"}, {"a"}),
    ({"users": {"a": "read"}}, {"guest": "write"}, set()),
    ({"guest": "read"}, {"guest": "read", "path": "/mnt/other"}, {"*"}),
    ({"guest": "read"}, None, {"*"}),
])
def test_lost_access(old, new, lost):
    def share(data):
        return data and Share(**{"name": "s", "path": "/mnt/s", **data})
    assert lost_access(share(old), share(new), KNOWN, KNOWN) == lost


def test_deleted_user_is_disconnected():
    share = Share("s", "/mnt/s", users={"a": "read", "b": "read"})
    assert lost_access(share, share, KNOWN, {"a"}) == {"b"}


def test_recycle_bin_per_share():
    on = render_share(Share("s", "/mnt/s", guest="read"), KNOWN)
    off = render_share(Share("s", "/mnt/s", guest="read", recycle=False), KNOWN)
    assert "vfs objects = catia fruit recycle streams_xattr" in on
    assert "vfs objects = catia fruit streams_xattr" in off and "recycle" not in off.split("vfs objects")[1]
    assert "fruit recycle" not in render([], KNOWN)


def test_server_settings_in_global_section():
    text = render([], KNOWN, settings=Settings(workgroup="HOME", server_string="Files (home)"))
    assert "workgroup = HOME\n" in text and "server string = Files (home)\n" in text
    assert "workgroup = MYGROUP\n" in render([], KNOWN)


def test_folders_outside_mnt_may_be_symlinks(tmp_path):
    os.symlink("/etc", tmp_path / "link")
    assert folder_problem(Share("l", str(tmp_path / "link"))) == (None, False)
    assert folder_problem(Share("r", "/")) == (None, False)
    message, block = folder_problem(Share("m", str(tmp_path / "missing")))
    assert "doesn't exist" in message and not block
