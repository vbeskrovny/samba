import json

import pytest

from app.store import Store

HASH = "8846F7EAEE8FB117AD06BDD830B7586C"  # "password"


@pytest.fixture
def store(tmp_path):
    (tmp_path / "smbusers").write_text(
        f"admin:2000:{'X' * 32}:{HASH}:[U          ]:LCT-68B9A1C2:\n"
        f"bob:2001:{'X' * 32}:{HASH}:[U          ]:LCT-68B9A1C2:\n"
    )
    (tmp_path / "shares.json").write_text(json.dumps({"shares": [
        {"name": "private", "path": "/mnt/private", "users": {"admin": "write"}, "browseable": False},
        {"name": "public", "path": "/mnt/public", "guest": "write"},
        {"name": "usb", "path": "/mnt/usb", "users": {"bob": "write"}},
    ]}))
    return Store(tmp_path)
