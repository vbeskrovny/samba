"""Generates smb.conf. Values must have passed store.check_share()."""

from .store import WRITE, Settings, Share, is_inside

GLOBAL = """\
[global]
   workgroup = {workgroup}
   server string = {server_string}
   server role = standalone server
   dns proxy = no
   map to guest = bad user
   pam password change = yes

   client ipc max protocol = SMB3
   client ipc min protocol = SMB2_10
   client max protocol = SMB3
   client min protocol = SMB2_10
   server max protocol = SMB3
   server min protocol = SMB2_10
   # On by default since Samba 4.23. Off keeps clients from creating symlinks.
   smb3 unix extensions = no

   force user = smbuser
   force group = smb
   create mask = 0666
   force create mode = 0666
   directory mask = 0777
   force directory mode = 0777
   follow symlinks = yes

   load printers = no
   printing = bsd
   printcap name = /dev/null
   disable spoolss = yes

   strict locking = no
   aio read size = 0
   aio write size = 0

   vfs objects = catia fruit streams_xattr
   recycle:keeptree = yes
   recycle:maxsize = 0
   recycle:repository = .deleted
   recycle:versions = yes
   fruit:delete_empty_adfiles = yes
   fruit:time machine = yes
   fruit:veto_appledouble = no
   fruit:wipe_intentionally_left_blank_rfork = yes
"""

VETO = (
    "/.apdisk/.DS_Store/.TemporaryItems/.Trashes/desktop.ini/ehthumbs.db/"
    "Network Trash Folder/Temporary Items/Thumbs.db/"
)

VFS = "catia fruit streams_xattr"
VFS_RECYCLE = "catia fruit recycle streams_xattr"

# FAT, exFAT and NTFS drives have no Unix permissions, so Samba needs root there.
ROOT_OWNED = "/mnt/usb"


def _yes(value: bool) -> str:
    return "yes" if value else "no"


def render_share(share: Share, known_users: set[str], blocked: bool = False) -> str:
    users = {name: level for name, level in sorted(share.users.items()) if name in known_users}
    writers = [name for name, level in users.items() if level == WRITE]
    lines = [f"[{share.name}]", f"   path = {share.path}", f"   browseable = {_yes(share.browseable)}"]
    if share.comment:
        lines.append(f"   comment = {share.comment}")
    if share.guest:
        lines += ["   guest ok = yes", f"   read only = {_yes(share.guest != WRITE)}"]
    else:
        lines.append("   guest ok = no")
        if users:
            lines.append(f"   valid users = {' '.join(users)}")
            lines.append(f"   read only = {_yes(len(writers) != len(users))}")
            if writers:
                lines.append(f"   write list = {' '.join(writers)}")
    # An empty "valid users" would let every user in, so switch the share off.
    if blocked or not (share.guest or users):
        lines.append("   available = no")
    if is_inside(share.path, ROOT_OWNED):
        lines.append("   force user = root")
    lines.append(f"   vfs objects = {VFS_RECYCLE if share.recycle else VFS}")
    lines += [f"   veto files = {VETO}", "   delete veto files = yes"]
    return "\n".join(lines) + "\n"


def render(
    shares: list[Share], known_users: set[str], blocked: set[str] = frozenset(), settings: Settings = Settings()
) -> str:
    head = GLOBAL.format(workgroup=settings.workgroup, server_string=settings.server_string)
    sections = [render_share(share, known_users, share.name in blocked) for share in shares]
    return "\n".join([head, *sections])
