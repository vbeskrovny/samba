"""Command line used by manage-samba-users.sh. Passwords come from stdin."""

import sys

from .store import Store, StoreError

USAGE = "usage: add|passwd|del <username> | list"


def main(args: list[str], store: Store) -> int:
    def password() -> str:
        return sys.stdin.readline().rstrip("\n")

    try:
        store.create_missing()
        match args:
            case ["add", name]:
                store.add_user(name, password())
                print(f"Added user '{name}'.")
            case ["passwd", name]:
                store.set_password(name, password())
                print(f"Password updated for '{name}'.")
            case ["del", name]:
                store.delete_user(name)
                print(f"Removed user '{name}'.")
            case ["list"]:
                for user in store.users():
                    print(f"{user.name}  uid={user.uid}")
            case _:
                print(USAGE, file=sys.stderr)
                return 2
    except StoreError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    import os

    sys.exit(main(sys.argv[1:], Store(os.environ.get("USERS_DIR", "/data/users"))))
