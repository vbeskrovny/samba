#!/usr/bin/env bash
# Manage Samba users from the command line. Uses the same code as the web
# GUI, and the running samba container applies changes within seconds,
# without a restart. Passwords are stored only as hashes, in samba-users/.
#
# Usage:
#   ./manage-samba-users.sh add <username>      # prompts for password
#   ./manage-samba-users.sh passwd <username>   # change password, prompts
#   ./manage-samba-users.sh del <username>
#   ./manage-samba-users.sh list
#   ./manage-samba-users.sh share-init <host-path> [mode]
#
# share-init bootstraps a NEW bind-mounted share directory (only needed
# once per directory): it's created owned by root by default, which the
# in-container smbuser (uid 100 / gid 101 "smb") can't write into.
# Folders under ./shares don't need it: they are created automatically.
# Not applicable to FAT/exFAT/NTFS drives, which have no per-file Unix
# permissions.

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SMBUSER_UID=100
SMBUSER_GID=101

usage() {
    echo "Usage: $0 {add|passwd|del} <username>" >&2
    echo "       $0 list" >&2
    echo "       $0 share-init <host-path> [mode]" >&2
    exit 1
}

store() {
    docker compose --progress quiet -f "$DIR/docker-compose.yml" \
        run --rm -T --no-deps samba-gui python3 -m app.cli "$@"
}

# Ask twice, then pass the password on stdin so it never shows up in `ps`.
store_with_password() {
    local pass1 pass2
    IFS= read -rs -p "New password: " pass1; echo
    IFS= read -rs -p "Confirm password: " pass2; echo
    [ "$pass1" = "$pass2" ] || { echo "Passwords do not match." >&2; exit 1; }
    printf '%s\n' "$pass1" | store "$@"
}

case "${1:-}" in
    add|passwd)
        [ $# -eq 2 ] || usage
        store_with_password "$1" "$2"
        ;;
    del)
        [ $# -eq 2 ] || usage
        store del "$2" </dev/null
        ;;
    list)
        [ $# -eq 1 ] || usage
        store list </dev/null
        ;;
    share-init)
        [ $# -eq 2 ] || [ $# -eq 3 ] || usage
        path="$2"
        mode="${3:-770}"
        mkdir -p "$path"
        chown "$SMBUSER_UID:$SMBUSER_GID" "$path"
        chmod "$mode" "$path"
        echo "Initialized '$path' (owner $SMBUSER_UID:$SMBUSER_GID, mode $mode)."
        echo "Now add its bind mount to docker-compose.yml, then add the share in the GUI."
        ;;
    *)
        usage
        ;;
esac
