"""Users and shares on disk: formats, validation and locked updates.

Used by the GUI, the command line and the sync process, so all three apply
the same rules.
"""

import fcntl
import hashlib
import json
import os
import re
import tempfile
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from .nthash import nt_hash

MIN_UID = 2000
READ, WRITE = "read", "write"
MAX_RECYCLE_DAYS = 3650

# Keys that older versions wrote into "settings"; ignored when reading.
OLD_SETTINGS = frozenset({"private_folders"})

RESERVED_USERS = frozenset(
    "root bin daemon adm lp sync shutdown halt mail news uucp operator man "
    "postmaster cron ftp sshd at squid xfs games cyrus vpopmail ntp smmsp "
    "guest nobody smbuser smb".split()
)
RESERVED_SHARES = frozenset({"global", "homes", "printers", "ipc", "print", "admin"})

_USER_RE = re.compile(r"[a-z][a-z0-9_-]{0,30}")
_SHARE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
_HASH_RE = re.compile(r"[0-9A-Fa-f]{32}")
_WORKGROUP_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,14}")
_TEXT_CHARS = " .,:!&()'+-_/"


class StoreError(ValueError):
    """Invalid input or data, with a message meant for the user."""


@dataclass(frozen=True)
class User:
    name: str
    uid: int
    nt_hash: str
    flags: str = "[U          ]"
    changed: str = "LCT-00000000"

    def line(self) -> str:
        return f"{self.name}:{self.uid}:{'X' * 32}:{self.nt_hash}:{self.flags}:{self.changed}:"


@dataclass(frozen=True)
class Share:
    """`guest` set means everyone has that access; `users` and `groups` are ignored."""

    name: str
    path: str
    guest: str | None = None
    users: dict[str, str] = field(default_factory=dict)
    groups: dict[str, str] = field(default_factory=dict)
    browseable: bool = True
    comment: str = ""
    # Deleted files go to .deleted; recycle_days > 0 empties it after that many days.
    recycle: bool = True
    recycle_days: int = 0


@dataclass(frozen=True)
class Settings:
    """Server-wide settings, kept in shares.json under "settings"."""

    admins: list[str] = field(default_factory=list)
    workgroup: str = "MYGROUP"
    server_string: str = "Samba Server"


def is_inside(path: str, root: str) -> bool:
    return path == root or path.startswith(root + "/")


def check_user_name(name: str) -> None:
    if not _USER_RE.fullmatch(name):
        raise StoreError(
            "User names start with a lowercase letter and use only lowercase "
            "letters, digits, - and _ (up to 31 characters)."
        )
    if name in RESERVED_USERS:
        raise StoreError(f"'{name}' is a system account name. Choose another one.")


def check_group(name: str, members: list[str]) -> None:
    if not isinstance(name, str) or not _USER_RE.fullmatch(name):
        raise StoreError(
            "Group names start with a lowercase letter and use only lowercase "
            "letters, digits, - and _ (up to 31 characters)."
        )
    if not isinstance(members, list) or not all(isinstance(member, str) for member in members):
        raise StoreError(f"The members of the group '{name}' are not valid.")


def check_password(password: str) -> None:
    if not password:
        raise StoreError("The password can't be empty.")
    if len(password) > 127 or not password.isprintable():
        raise StoreError("Use up to 127 characters, without line breaks or control characters.")


def _allowed(text: str, extra: str) -> bool:
    return all(char.isalnum() or char in extra for char in text)


def check_folder(path: str) -> None:
    """A plain absolute folder path, safe to write into smb.conf."""
    if not isinstance(path, str) or not _allowed(path, " ._-/"):
        raise StoreError("The folder may contain only letters, digits, spaces and . _ - /")
    if path == "/":
        return
    parts = path.split("/")
    if not path.startswith("/"):
        raise StoreError("The folder must be a full path, for example /mnt/usb/disk/photos.")
    if any(part in ("", ".", "..") or part != part.strip() for part in parts[1:]):
        raise StoreError("The folder path is not valid.")


def check_share(share: Share) -> None:
    """Reject anything that could break out of its line in smb.conf."""
    if not isinstance(share.name, str) or not _SHARE_RE.fullmatch(share.name):
        raise StoreError("Share names use letters, digits, - and _ (up to 32 characters).")
    if share.name.lower() in RESERVED_SHARES:
        raise StoreError(f"'{share.name}' is reserved by Samba. Choose another name.")
    check_folder(share.path)

    if share.guest not in (None, READ, WRITE):
        raise StoreError("Unknown access level.")
    if not isinstance(share.users, dict) or not isinstance(share.groups, dict):
        raise StoreError("The user or group list is not valid.")
    for name in share.users:
        check_user_name(name)
    for name in share.groups:
        check_group(name, [])
    if not {*share.users.values(), *share.groups.values()} <= {READ, WRITE}:
        raise StoreError("Unknown access level.")
    if not isinstance(share.browseable, bool):
        raise StoreError("The visibility setting is not valid.")
    if not isinstance(share.recycle, bool):
        raise StoreError("The recycle bin setting is not valid.")
    if type(share.recycle_days) is not int or not 0 <= share.recycle_days <= MAX_RECYCLE_DAYS:
        raise StoreError(f"Keep deleted files for 0 to {MAX_RECYCLE_DAYS} days (0 means forever).")
    comment = share.comment
    if not isinstance(comment, str) or len(comment) > 60 or not _allowed(comment, _TEXT_CHARS):
        raise StoreError("The comment may contain only letters, digits and simple punctuation.")


def parse_users(text: str) -> list[User]:
    users: list[User] = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split(":")
        if len(parts) < 6 or not parts[1].isascii() or not parts[1].isdigit():
            raise StoreError(f"smbusers line {number} is not valid.")
        user = User(parts[0], int(parts[1]), parts[3], parts[4], parts[5])
        check_user_name(user.name)
        if user.uid < MIN_UID:
            raise StoreError(f"smbusers line {number}: the uid must be {MIN_UID} or higher.")
        if not _HASH_RE.fullmatch(user.nt_hash):
            raise StoreError(f"smbusers line {number} has no valid password hash.")
        if any(user.name == other.name or user.uid == other.uid for other in users):
            raise StoreError(f"smbusers line {number} repeats a name or uid.")
        users.append(user)
    return users


def check_settings(settings: Settings) -> None:
    if not isinstance(settings.admins, list):
        raise StoreError("The settings are not valid.")
    for name in settings.admins:
        check_user_name(name)
    workgroup = settings.workgroup
    if not isinstance(workgroup, str) or not _WORKGROUP_RE.fullmatch(workgroup):
        raise StoreError("The workgroup uses letters, digits, - and _ (up to 15 characters).")
    text = settings.server_string
    if not isinstance(text, str) or not text or len(text) > 60 or not _allowed(text, _TEXT_CHARS):
        raise StoreError("The server description may contain only letters, digits and simple punctuation.")


def parse_settings(text: str) -> Settings:
    try:
        data = json.loads(text)
    except ValueError as error:
        raise StoreError("shares.json is not valid.") from error
    try:
        fields = data.get("settings", {})
        settings = Settings(**{key: value for key, value in fields.items() if key not in OLD_SETTINGS})
    except (AttributeError, TypeError) as error:
        raise StoreError("The settings in shares.json are not valid.") from error
    check_settings(settings)
    return settings


def parse_shares(text: str) -> list[Share]:
    parse_settings(text)
    try:
        shares = [Share(**item) for item in json.loads(text)["shares"]]
    except (ValueError, KeyError, TypeError) as error:
        raise StoreError("shares.json is not valid.") from error
    seen: set[str] = set()
    for share in shares:
        check_share(share)
        if share.name.lower() in seen:
            raise StoreError(f"The share '{share.name}' exists twice.")
        seen.add(share.name.lower())
    return shares


def parse_groups(text: str) -> dict[str, list[str]]:
    try:
        groups = json.loads(text).get("groups", {})
    except (ValueError, AttributeError) as error:
        raise StoreError("shares.json is not valid.") from error
    if not isinstance(groups, dict):
        raise StoreError("The groups in shares.json are not valid.")
    for name, members in groups.items():
        check_group(name, members)
    return groups


def expand_groups(shares: list[Share], groups: dict[str, list[str]]) -> list[Share]:
    """Replace groups by their members. The highest access a user has wins."""
    result = []
    for share in shares:
        users = dict(share.users)
        for group, level in share.groups.items():
            for member in groups.get(group, []):
                if users.get(member) != WRITE:
                    users[member] = level
        result.append(replace(share, users=users, groups={}))
    return result


def write_atomic(path: Path, text: str, mode: int = 0o600) -> None:
    handle, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


EMPTY_SHARES = '{"shares": []}'


class Store:
    def __init__(self, folder: str | Path):
        self.folder = Path(folder)
        self.users_file = self.folder / "smbusers"
        self.shares_file = self.folder / "shares.json"

    def read(self) -> tuple[str, str]:
        """Raw text of both files."""
        try:
            return (self.users_file.read_text("utf-8"), self.shares_file.read_text("utf-8"))
        except (OSError, UnicodeDecodeError) as error:
            raise StoreError(f"Can't read the user or share file: {error}") from error

    def create_missing(self) -> None:
        """Start a new install with no users and no shares.

        Only the GUI and the command line do this. The sync never does, so a
        file that disappears while Samba runs keeps the last working state.
        """
        with self._lock():
            for path, text in ((self.users_file, ""), (self.shares_file, EMPTY_SHARES)):
                if not path.exists():
                    write_atomic(path, text)

    def digest(self) -> str:
        return digest(*self.read())

    def users(self) -> list[User]:
        return parse_users(self.read()[0])

    def shares(self) -> list[Share]:
        return parse_shares(self.read()[1])

    def groups(self) -> dict[str, list[str]]:
        return parse_groups(self.read()[1])

    def settings(self) -> Settings:
        return parse_settings(self.read()[1])

    @contextmanager
    def _lock(self):
        with open(self.folder / ".lock", "w") as file:
            fcntl.flock(file, fcntl.LOCK_EX)
            yield

    def _write_users(self, users: list[User]) -> None:
        write_atomic(self.users_file, "".join(user.line() + "\n" for user in users))

    def _write_shares(self, shares: list[Share], groups: dict[str, list[str]], settings: Settings | None = None) -> None:
        settings = settings or self.settings()
        data = {"settings": asdict(settings), "groups": groups, "shares": [asdict(share) for share in shares]}
        write_atomic(self.shares_file, json.dumps(data, indent=2, ensure_ascii=False) + "\n")

    def add_user(self, name: str, password: str) -> None:
        check_user_name(name)
        check_password(password)
        with self._lock():
            users = self.users()
            if any(user.name == name for user in users):
                raise StoreError(f"The user '{name}' already exists.")
            uid = max([MIN_UID - 1, *(user.uid for user in users)]) + 1
            self._write_users([*users, User(name, uid, nt_hash(password), changed=_now())])

    def set_password(self, name: str, password: str) -> None:
        check_password(password)
        with self._lock():
            users = self.users()
            _require(name, users, "user")
            self._write_users([
                User(user.name, user.uid, nt_hash(password), user.flags, _now())
                if user.name == name else user
                for user in users
            ])

    def rename_user(self, old: str, new: str) -> None:
        """Keeps the password, uid, share access, groups and admin rights."""
        check_user_name(new)
        with self._lock():
            users, shares, groups, settings = self.users(), self.shares(), self.groups(), self.settings()
            _require(old, users, "user")
            if any(user.name == new for user in users):
                raise StoreError(f"The user '{new}' already exists.")
            self._write_shares(
                [replace(share, users=_renamed(share.users, old, new)) for share in shares],
                {group: sorted(new if user == old else user for user in members) for group, members in groups.items()},
                replace(settings, admins=sorted(new if admin == old else admin for admin in settings.admins)),
            )
            self._write_users([replace(user, name=new) if user.name == old else user for user in users])

    def delete_user(self, name: str) -> None:
        """Also leaves every share and group, so a reused name gets no access."""
        with self._lock():
            users, shares, groups = self.users(), self.shares(), self.groups()
            _require(name, users, "user")
            settings = self.settings()
            self._write_shares(
                [replace(share, users=_without(share.users, name)) for share in shares],
                {group: [user for user in members if user != name] for group, members in groups.items()},
                replace(settings, admins=[admin for admin in settings.admins if admin != name]),
            )
            self._write_users([user for user in users if user.name != name])

    def save_share(self, share: Share, replaces: str | None = None) -> None:
        """Add a share, or replace the one named `replaces`."""
        with self._lock():
            check_share(share)
            shares = self.shares()
            if replaces is not None:
                _require(replaces, shares, "share")
            known = {user.name for user in self.users()}
            if unknown := set(share.users) - known:
                raise StoreError(f"Unknown user: {', '.join(sorted(unknown))}.")
            groups = self.groups()
            if unknown := set(share.groups) - set(groups):
                raise StoreError(f"Unknown group: {', '.join(sorted(unknown))}.")
            others = [other for other in shares if other.name != replaces]
            if any(other.name.lower() == share.name.lower() for other in others):
                raise StoreError(f"The share '{share.name}' already exists.")
            if replaces is None:
                shares.append(share)
            else:
                shares = [share if other.name == replaces else other for other in shares]
            self._write_shares(shares, groups)

    def delete_share(self, name: str) -> None:
        with self._lock():
            shares = self.shares()
            _require(name, shares, "share")
            self._write_shares([share for share in shares if share.name != name], self.groups())

    def save_group(self, name: str, members: list[str], new: bool = False) -> None:
        check_group(name, members)
        with self._lock():
            groups = self.groups()
            if new and name in groups:
                raise StoreError(f"The group '{name}' already exists.")
            if not new and name not in groups:
                raise StoreError(f"The group '{name}' doesn't exist.")
            if unknown := set(members) - {user.name for user in self.users()}:
                raise StoreError(f"Unknown user: {', '.join(sorted(unknown))}.")
            self._write_shares(self.shares(), {**groups, name: sorted(set(members))})

    def rename_group(self, old: str, new: str) -> None:
        """Every share that uses the group follows it."""
        check_group(new, [])
        with self._lock():
            groups = self.groups()
            if old not in groups:
                raise StoreError(f"The group '{old}' doesn't exist.")
            if new in groups:
                raise StoreError(f"The group '{new}' already exists.")
            shares = [replace(share, groups=_renamed(share.groups, old, new)) for share in self.shares()]
            self._write_shares(shares, _renamed(groups, old, new))

    def delete_group(self, name: str) -> None:
        with self._lock():
            groups = self.groups()
            if name not in groups:
                raise StoreError(f"The group '{name}' doesn't exist.")
            shares = [replace(share, groups=_without(share.groups, name)) for share in self.shares()]
            self._write_shares(shares, _without(groups, name))


    def save_settings(self, settings: Settings) -> None:
        check_settings(settings)
        settings = replace(settings, admins=sorted(set(settings.admins)))
        with self._lock():
            if unknown := set(settings.admins) - {user.name for user in self.users()}:
                raise StoreError(f"Unknown user: {', '.join(sorted(unknown))}.")
            self._write_shares(self.shares(), self.groups(), settings)


def digest(users_text: str, shares_text: str) -> str:
    return hashlib.sha256(f"{users_text}\0{shares_text}".encode()).hexdigest()


def _now() -> str:
    return f"LCT-{int(time.time()):08X}"


def _without(items: dict, key: str) -> dict:
    return {name: value for name, value in items.items() if name != key}


def _renamed(items: dict, old: str, new: str) -> dict:
    """The same dict, in the same order, with one key renamed."""
    return {new if key == old else key: value for key, value in items.items()}


def _require(name: str, items: list, kind: str) -> None:
    if not any(item.name == name for item in items):
        raise StoreError(f"The {kind} '{name}' doesn't exist.")
