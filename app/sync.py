"""Runs smbd and applies changes to users and shares while it is running."""

import json
import os
import pwd
import signal
import subprocess
import sys
import time
from pathlib import Path

from .channel import Responder
from .connections import summarize
from .folders import list_folders, make_folder
from .recycle import Recycler
from .smbconf import render
from .store import (
    MIN_UID, READ, WRITE, Settings, Share, Store, StoreError, User, digest, expand_groups,
    is_inside, parse_groups, parse_settings, parse_shares, parse_users, write_atomic,
)

POLL_SECONDS = 2
BROWSE_SECONDS = 0.2
CONF = Path("/etc/samba/smb.conf")
PRIVATE = Path("/var/lib/samba/private")


def run(*command: str) -> str:
    result = subprocess.run(command, capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()[-1:]
        raise RuntimeError(f"{command[0]} failed: {' '.join(detail)}")
    return result.stdout


def top_folder(path: str) -> str:
    return "/".join(path.split("/")[:3])


def folder_problem(share: Share) -> tuple[str | None, bool]:
    """Return (message, must_block) for the share's folder.

    A share inside /mnt must stay on its mounted host folder: a symlink there
    must not lead to another drive or into the container.
    """
    real = os.path.realpath(share.path)
    if is_inside(share.path, "/mnt") and share.path != "/mnt" and not is_inside(real, top_folder(share.path)):
        return f"{share.name}: the folder leads outside {top_folder(share.path)}, so it is off.", True
    if os.path.isdir(real):
        return None, False
    return f"{share.name}: the folder {share.path} doesn't exist.", False


def access_of(share: Share, known: set[str]) -> dict[str, str]:
    """Who can do what; '*' stands for everyone."""
    if share.guest:
        return {"*": share.guest}
    return {name: level for name, level in share.users.items() if name in known}


def lost_access(old: Share, new: Share | None, old_known: set[str], new_known: set[str]) -> set[str]:
    """Who lost access, fully or just writing; '*' means the whole share must be closed."""
    if new is None or new.path != old.path:
        return {"*"}
    after = access_of(new, new_known)
    lost = set()
    for name, level in access_of(old, old_known).items():
        now = after.get(name, after.get("*"))
        if now is None or (level == WRITE and now == READ):
            lost.add(name)
    return lost


class Sync:
    def __init__(self, store: Store, status_file: Path):
        self.store = store
        self.status_file = status_file
        self.last_good = PRIVATE / "last-good"
        self.smbd: subprocess.Popen | None = None
        self.users: dict[str, User] = {}
        self.shares: dict[str, Share] = {}
        self.applied: str | None = None
        self.last_error: str | None = None
        self.blocked: set[str] = set()
        self.responder = Responder(store.folder, status_file.parent, {
            "list": lambda request: list_folders(request.get("path")),
            "mkdir": lambda request: make_folder(request.get("path"), request.get("name")),
            "connections": lambda _request: summarize(json.loads(run("smbstatus", "-j"))),
        })
        self.recycler = Recycler(store.folder, status_file.parent, PRIVATE / "recycle-state.json")

    # --- status -----------------------------------------------------------

    def report(self, state: str, error: str | None = None, warnings: list[str] = ()) -> None:
        data = {"digest": state, "error": error, "warnings": list(warnings)}
        write_atomic(self.status_file, json.dumps(data))
        if error and error != self.last_error:
            print(f"sync: {error}", flush=True)
        self.last_error = error

    # --- applying ---------------------------------------------------------

    def disconnect_users(self, names: set[str]) -> None:
        if not self.smbd or not names:
            return
        sessions = json.loads(run("smbstatus", "-j")).get("sessions", {})
        for session in sessions.values():
            if session["username"] in names:
                try:
                    os.kill(int(session["server_id"]["pid"]), signal.SIGTERM)
                except ProcessLookupError:
                    pass

    def apply_users(self, users: dict[str, User], users_text: str) -> None:
        accounts = {entry.pw_name: entry.pw_uid for entry in pwd.getpwall()}
        existing = {name: uid for name, uid in accounts.items() if MIN_UID <= uid < 65534}
        for name in users:
            if name in accounts and name not in existing:
                raise StoreError(f"'{name}' is a system account name.")

        gone = {name for name, uid in existing.items() if name not in users or users[name].uid != uid}
        for name in gone:
            subprocess.run(["pdbedit", "-x", name], capture_output=True, timeout=60)
        # Before deluser: afterwards smbstatus no longer knows the session's name.
        self.disconnect_users(gone)
        for name in gone:
            run("deluser", name)
        for name, user in users.items():
            if name not in existing or name in gone:
                run("adduser", "-D", "-H", "-s", "/sbin/nologin", "-u", str(user.uid), name)

        # pdbedit locks and chmods its input, so give it a private copy.
        copy = PRIVATE / "import.smbpasswd"
        write_atomic(copy, users_text)
        try:
            run("pdbedit", "-i", f"smbpasswd:{copy}")
        finally:
            copy.unlink(missing_ok=True)

        changed = {
            name for name, old in self.users.items()
            if name in users and users[name].nt_hash != old.nt_hash
        }
        self.disconnect_users(changed)

    def apply_shares(
        self, shares: dict[str, Share], users: dict[str, User], settings: Settings = Settings()
    ) -> list[str]:
        warnings, blocked = [], set()
        for share in shares.values():
            message, must_block = folder_problem(share)
            if message:
                warnings.append(message)
            if must_block:
                blocked.add(share.name)

        candidate = CONF.with_suffix(".new")
        write_atomic(candidate, render(list(shares.values()), set(users), blocked, settings), 0o644)
        run("testparm", "-s", str(candidate))
        os.replace(candidate, CONF)
        self.blocked = blocked

        if self.smbd:
            run("smbcontrol", "smbd", "reload-config")
            # close-denied-share would also cut users who may stay, because
            # shares run as "force user". End the affected sessions instead.
            for name, old in self.shares.items():
                lost = lost_access(old, shares.get(name), set(self.users), set(users))
                if "*" in lost or name in blocked:
                    run("smbcontrol", "smbd", "close-share", name)
                else:
                    self.disconnect_users(lost)
        return warnings

    def apply(self, users_text: str, shares_text: str) -> list[str]:
        users = {user.name: user for user in parse_users(users_text)}
        expanded = expand_groups(parse_shares(shares_text), parse_groups(shares_text))
        shares = {share.name: share for share in expanded}
        self.apply_users(users, users_text)
        warnings = self.apply_shares(shares, users, parse_settings(shares_text))
        self.users, self.shares = users, shares
        self.last_good.mkdir(mode=0o700, exist_ok=True)
        write_atomic(self.last_good / "smbusers", users_text)
        write_atomic(self.last_good / "shares.json", shares_text)
        return warnings

    def tick(self) -> None:
        """Apply the current files if they changed. Errors keep the old state."""
        state = ""
        try:
            texts = self.store.read()
            state = digest(*texts)
            if state == self.applied:
                return
            warnings = self.apply(*texts)
            self.applied = state
            self.report(state, warnings=warnings)
            print("sync: applied users and shares", flush=True)
        except (StoreError, RuntimeError, OSError, subprocess.TimeoutExpired, ValueError) as error:
            self.applied = None
            self.report(state, error=str(error))

    # --- process ----------------------------------------------------------

    def start(self) -> None:
        # The account database is always rebuilt from smbusers. secrets.tdb,
        # which holds the server's identity, stays.
        (PRIVATE / "passdb.tdb").unlink(missing_ok=True)
        write_atomic(CONF, render([], set()), 0o644)
        self.tick()
        if self.applied is None and self.last_good.is_dir():
            try:
                self.apply(*Store(self.last_good).read())
                print("sync: started with the last working users and shares", flush=True)
            except (StoreError, RuntimeError, OSError) as error:
                print(f"sync: last working state failed too: {error}", flush=True)
        self.smbd = subprocess.Popen(
            ["smbd", "--foreground", "--debug-stdout", "--no-process-group"],
            stdin=subprocess.DEVNULL,
            # smbd signals its whole process group on exit, so give it its own.
            start_new_session=True,
        )

    def stop(self, *_args) -> None:
        if self.smbd:
            self.smbd.terminate()
            try:
                self.smbd.wait(8)
            except subprocess.TimeoutExpired:
                self.smbd.kill()
        sys.exit(0)

    def run_forever(self) -> None:
        signal.signal(signal.SIGTERM, self.stop)
        signal.signal(signal.SIGINT, self.stop)
        self.start()
        next_tick = time.monotonic() + POLL_SECONDS
        while True:
            try:
                sys.exit(self.smbd.wait(BROWSE_SECONDS) or 1)
            except subprocess.TimeoutExpired:
                pass
            try:
                self.responder.poll()
                self.recycler.poll(self.shares, self.blocked)
            except OSError as error:
                print(f"sync: can't answer a request from the GUI: {error}", flush=True)
            if time.monotonic() >= next_tick:
                self.tick()
                next_tick = time.monotonic() + POLL_SECONDS


def main() -> None:
    for folder in ("/run/samba", "/var/cache/samba", "/var/log/samba", PRIVATE):
        os.makedirs(folder, exist_ok=True)
    status = Path(os.environ.get("STATUS_DIR", "/data/status")) / "status.json"
    Sync(Store(os.environ.get("USERS_DIR", "/data/users")), status).run_forever()


if __name__ == "__main__":
    main()
