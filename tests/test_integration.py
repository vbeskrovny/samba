"""Runs the real sync process and smbd. Only for the disposable test container."""

import json
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.store import Share, Store

pytestmark = pytest.mark.skipif(
    not Path("/usr/sbin/smbd").exists() or Path("/data").exists(), reason="needs the test container"
)
USERS, STATUS = Path("/tmp/it/users"), Path("/tmp/it/status")


def smb(share, command, user=None, password="pw"):
    auth = ["-U", f"{user}%{password}"] if user else ["-N"]
    result = subprocess.run(
        ["smbclient", f"//localhost/{share}", *auth, "-c", command], capture_output=True, text=True, timeout=30
    )
    return result.returncode == 0 and "NT_STATUS" not in result.stdout + result.stderr


def put(share, user=None, password="pw", name="f"):
    return smb(share, f"put /etc/hostname {name}", user, password)


class Server:
    def __init__(self):
        self.store = Store(USERS)
        self.process = None

    def start(self):
        env = {**os.environ, "USERS_DIR": str(USERS), "STATUS_DIR": str(STATUS)}
        self.process = subprocess.Popen([sys.executable, "-m", "app.sync"], env=env)
        wait(lambda: smb("public", "ls"))

    def stop(self):
        self.process.terminate()
        self.process.wait(15)

    def synced(self):
        wait(lambda: self.status()["digest"] == self.store.digest())
        assert self.status()["error"] is None
        return self.status()

    def status(self):
        try:
            return json.loads((STATUS / "status.json").read_text())
        except FileNotFoundError:
            return {"digest": None}


def wait(check, seconds=20):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return
        time.sleep(0.3)
    raise AssertionError("timed out")


class Session:
    """An smbclient connection that stays open. It only flushes its output to a terminal."""

    def __init__(self, share, user):
        self.terminal, side = pty.openpty()
        self.process = subprocess.Popen(
            ["smbclient", f"//localhost/{share}", "-U", f"{user}%pw"], stdin=side, stdout=side, stderr=side
        )
        os.close(side)
        assert self.works()

    def works(self):
        """List the folder; a closed connection prints an error or ends."""
        output = ""
        try:
            os.write(self.terminal, b"ls\n")
            while select.select([self.terminal], [], [], 10)[0]:
                output += os.read(self.terminal, 4096).decode(errors="replace")
                if "blocks available" in output:
                    return True
                if "NT_STATUS" in output:
                    return False
        except OSError:
            pass
        return False


SHARE_FOLDERS = ("new", "team", "grouped", "empty", "renamed")


@pytest.fixture(scope="module")
def server():
    # Share folders must exist: Samba doesn't create them.
    for folder in ("private", "public", "usb", "shares", "media", *(f"shares/{name}" for name in SHARE_FOLDERS)):
        os.makedirs(f"/mnt/{folder}", exist_ok=True)
        os.chown(f"/mnt/{folder}", 0 if folder == "usb" else 100, 0 if folder == "usb" else 101)
    os.chmod("/mnt/usb", 0o700)
    USERS.mkdir(parents=True)
    STATUS.mkdir()
    (USERS / "smbusers").write_text("")
    (USERS / "shares.json").write_text('{"shares": []}')
    server = Server()
    for name in ("admin", "bob", "carl"):
        server.store.add_user(name, "pw")
    server.store.save_share(Share("private", "/mnt/private", users={"admin": "write"}, browseable=False))
    server.store.save_share(Share("public", "/mnt/public", guest="write"))
    server.store.save_share(Share("usb", "/mnt/usb", users={"bob": "write"}))
    server.start()
    yield server
    server.stop()


def test_access_rules(server):
    assert put("public") and put("private", "admin") and put("usb", "bob")
    assert not smb("private", "ls") and not smb("private", "ls", "bob")
    assert not smb("usb", "ls") and not smb("usb", "ls", "admin")
    assert not smb("private", "ls", "admin", "wrong")
    assert os.stat("/mnt/usb/f").st_uid == 0
    assert (os.stat("/mnt/public/f").st_uid, os.stat("/mnt/public/f").st_gid) == (100, 101)


def test_deleted_files_go_to_the_recycle_folder(server):
    assert put("public", name="gone") and smb("public", "del gone")
    assert os.path.exists("/mnt/public/.deleted/gone")


def test_recycle_bin_off_and_emptied(server):
    from app.recycle import request_empty
    server.store.save_share(Share("public", "/mnt/public", guest="write", recycle=False), replaces="public")
    server.synced()
    assert put("public", name="really") and smb("public", "del really")
    assert not os.path.exists("/mnt/public/.deleted/really")
    request_empty(USERS, "public")
    wait(lambda: not os.path.exists("/mnt/public/.deleted/gone"))
    server.store.save_share(Share("public", "/mnt/public", guest="write"), replaces="public")
    server.synced()


def test_user_changes_apply_live(server):
    pid = server.process.pid
    server.store.add_user("anna", "first")
    server.store.save_share(Share("new", "/mnt/shares/new", users={"anna": "write", "carl": "read"}))
    server.synced()
    assert put("new", "anna", "first")
    assert smb("new", "ls", "carl") and not put("new", "carl", name="denied")
    server.store.set_password("anna", "second")
    server.synced()
    assert smb("new", "ls", "anna", "second") and not smb("new", "ls", "anna", "first")

    uid = server.store.users()[-1].uid
    server.store.delete_user("anna")
    server.store.add_user("otto", "pw")
    assert server.store.users()[-1].uid == uid
    server.synced()
    assert not smb("new", "ls", "anna", "second") and not smb("new", "ls", "otto")
    server.store.add_user("anna", "third")
    server.synced()
    assert not smb("new", "ls", "anna", "third")
    assert server.process.pid == pid and server.process.poll() is None


def test_lost_access_cuts_only_those_sessions(server):
    share = Share("team", "/mnt/shares/team", users={"admin": "write", "bob": "write", "carl": "write"})
    server.store.save_share(share)
    server.synced()
    admin, bob, carl = (Session("team", name) for name in ("admin", "bob", "carl"))
    server.store.save_share(Share("team", share.path, users={"admin": "write", "carl": "write"}), "team")
    server.synced()
    wait(lambda: not bob.works())
    assert admin.works() and carl.works()
    server.store.delete_user("carl")
    server.synced()
    wait(lambda: not carl.works())
    assert admin.works()
    server.store.delete_share("team")
    server.synced()
    wait(lambda: not admin.works())


def test_group_membership_applies_live(server):
    server.store.add_user("dora", "pw")
    server.store.save_group("team", ["bob"], new=True)
    server.store.save_share(Share("grouped", "/mnt/shares/grouped", groups={"team": "write"}))
    server.synced()
    assert put("grouped", "bob") and not smb("grouped", "ls", "dora")
    server.store.save_group("team", ["bob", "dora"])
    server.synced()
    bob, dora = Session("grouped", "bob"), Session("grouped", "dora")
    server.store.save_group("team", ["bob"])
    server.synced()
    wait(lambda: not dora.works())
    assert bob.works() and not smb("grouped", "ls", "dora")
    server.store.delete_group("team")
    server.synced()
    assert not smb("grouped", "ls", "bob")


def test_share_without_users_is_closed_to_everyone(server):
    server.store.save_share(Share("empty", "/mnt/shares/empty"))
    server.synced()
    assert not smb("empty", "ls") and not smb("empty", "ls", "admin")


def test_symlink_out_of_the_folder_is_blocked(server):
    os.symlink("/mnt/private", "/mnt/public/link")
    server.store.save_share(Share("link", "/mnt/public/link", guest="read"))
    assert "leads outside" in server.synced()["warnings"][0]
    assert not smb("link", "ls") and not smb("public", "cd link; ls")
    server.store.delete_share("link")
    server.synced()


def test_bad_file_keeps_last_state_even_after_restart(server):
    good = server.store.shares_file.read_text()
    server.store.shares_file.write_text("{")
    wait(lambda: server.status()["error"])
    assert put("public")
    server.stop()
    server.start()
    assert put("public") and put("private", "admin") and not smb("private", "ls")
    server.store.shares_file.write_text(good)
    server.synced()


def test_rendered_config_has_no_unknown_settings(server):
    result = subprocess.run(["testparm", "-s"], capture_output=True, text=True)
    assert result.returncode == 0
    assert "Unknown" not in result.stderr and "Ignoring" not in result.stderr


def test_gui_requests_answered_by_the_sync_process(server):
    from app.channel import Requester
    channel = Requester(USERS, STATUS, timeout=10)
    session = Session("usb", "bob")
    try:
        answer = channel.ask("connections")
        assert any(row["user"] == "bob" and "usb" in row["shares"] for row in answer["sessions"])
    finally:
        session.process.terminate()
        session.process.wait(10)
    answer = channel.ask("mkdir", path="/mnt/shares", name="made in gui")
    assert answer["path"] == "/mnt/shares/made in gui"
    stat = os.stat("/mnt/shares/made in gui")
    assert (stat.st_uid, stat.st_gid) == (100, 101)
    assert "made in gui" in [f["name"] for f in channel.ask("list", path="/mnt/shares")["folders"]]


def test_server_settings_apply_live(server):
    from app.store import Settings
    server.store.save_settings(Settings(workgroup="TESTGROUP", server_string="Test files"))
    server.synced()
    conf = Path("/etc/samba/smb.conf").read_text()
    assert "workgroup = TESTGROUP" in conf and "server string = Test files" in conf
    server.store.save_settings(Settings())
    server.synced()


def test_rename_user_keeps_password_and_ends_old_sessions(server):
    server.store.add_user("erin", "pw")
    server.store.save_share(Share("renamed", "/mnt/shares/renamed", users={"erin": "write"}))
    server.synced()
    session = Session("renamed", "erin")
    server.store.rename_user("erin", "erika")
    server.synced()
    wait(lambda: not session.works())
    assert put("renamed", "erika") and not smb("renamed", "ls", "erin")
