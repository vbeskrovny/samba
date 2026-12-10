import stat

import pytest

from app.cli import main as cli
from app.nthash import md4, nt_hash
from app.store import Settings, Share, Store, StoreError, check_share, expand_groups, parse_groups, parse_shares, parse_users


@pytest.mark.parametrize("data, expected", [
    (b"", "31d6cfe0d16ae931b73c59d7e0c089c0"),
    (b"abc", "a448017aaf21d8525fc10ae87aa6729d"),
    (b"1234567890" * 8, "e33b4ddc9c38f2199c3e7b164fcc0536"),
])
def test_md4_matches_rfc1320(data, expected):
    assert md4(data).hex() == expected


def test_nt_hash():
    assert nt_hash("password") == "8846F7EAEE8FB117AD06BDD830B7586C"


def test_users_round_trip_unchanged(store):
    before = store.users_file.read_text()
    assert "".join(user.line() + "\n" for user in store.users()) == before


def test_add_user(store):
    store.add_user("anna", "it's $ecret;")
    user = store.users()[-1]
    assert (user.name, user.uid, user.nt_hash) == ("anna", 2002, nt_hash("it's $ecret;"))
    assert stat.S_IMODE(store.users_file.stat().st_mode) == 0o600


@pytest.mark.parametrize("name", ["", "root", "smbuser", "Anna", "a b", "a:b", "a\n", "-a", "1a", "ä"])
def test_bad_user_names(store, name):
    with pytest.raises(StoreError):
        store.add_user(name, "secret")


def test_duplicate_user_and_bad_passwords(store):
    with pytest.raises(StoreError):
        store.add_user("bob", "secret")
    for password in ("", "a\nb", "x" * 128):
        with pytest.raises(StoreError):
            store.set_password("bob", password)


def test_set_password_changes_only_that_user(store):
    store.set_password("bob", "new")
    admin, bob = store.users()
    assert bob.nt_hash == nt_hash("new") and admin.nt_hash == nt_hash("password")


def test_deleted_user_leaves_every_share(store):
    store.delete_user("bob")
    assert [user.name for user in store.users()] == ["admin"]
    assert {share.name: share.users for share in store.shares()}["usb"] == {}


@pytest.mark.parametrize("line", [
    "broken", "root:0:X:" + "A" * 32 + ":[U]:LCT-0:", "low:100:X:" + "A" * 32 + ":[U]:LCT-0:",
    "nohash:2005:X:XX:[U]:LCT-0:",
])
def test_bad_smbusers_lines(line):
    with pytest.raises(StoreError):
        parse_users(line)


@pytest.mark.parametrize("changes", [
    {"name": "global"}, {"name": "Homes"}, {"name": "a b"}, {"name": "x]\n[y"}, {"name": ""},
    {"path": "etc"}, {"path": ""}, {"path": "//"}, {"path": "/mnt/"}, {"path": "/mnt/a/../b"}, {"path": "/mnt/a "},
    {"path": "/mnt/a\n   root preexec = id"}, {"path": "/mnt/%u"}, {"path": "/mnt/a\\"},
    {"comment": "x\\"}, {"comment": "x\nroot preexec = id"}, {"comment": "%U"}, {"comment": "x" * 61},
    {"guest": "all"}, {"users": {"bob": "admin"}}, {"users": {"bob\nx": "read"}}, {"browseable": "no"},
    {"recycle": "yes"}, {"recycle_days": -1}, {"recycle_days": 3651}, {"recycle_days": "7"},
    {"recycle_days": True}, {"recycle_days": 1.5},
])
def test_rejected_shares(changes):
    with pytest.raises(StoreError):
        check_share(Share(**{"name": "ok", "path": "/mnt/shares/ok", **changes}))


def test_valid_share():
    check_share(Share("Fotos_2026", "/mnt/shares/Fotos für Oma", comment="Bilder, März (neu)"))


@pytest.mark.parametrize("path", ["/", "/etc", "/mnt", "/mnt/usb", "/mnt/usb/disk", "/root", "/home/x"])
def test_any_folder_can_be_shared_with_everyone(path):
    check_share(Share("any", path, guest="write"))


def test_save_share(store):
    store.save_share(Share("new", "/mnt/shares/new", users={"bob": "read"}))
    store.save_share(Share("renamed", "/mnt/shares/new", guest="read"), replaces="new")
    assert [share.name for share in store.shares()] == ["private", "public", "usb", "renamed"]
    for share, replaces in [
        (Share("PUBLIC", "/mnt/shares/x"), None),
        (Share("x", "/mnt/shares/x", users={"ghost": "read"}), None),
        (Share("x", "/mnt/shares/x"), "missing"),
    ]:
        with pytest.raises(StoreError):
            store.save_share(share, replaces)


def test_delete_share(store):
    store.delete_share("public")
    assert [share.name for share in store.shares()] == ["private", "usb"]


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"shares": [{"name": "a"}]}', '{"shares": [{"bad": 1}]}'])
def test_bad_shares_file(text):
    with pytest.raises(StoreError):
        parse_shares(text)


def test_missing_file_is_an_error(store):
    store.shares_file.unlink()
    with pytest.raises(StoreError):
        store.shares()


def test_cli(store, monkeypatch, capsys):
    import io

    def call(*args, stdin=""):
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        return cli(list(args), store)

    assert call("add", "anna", stdin="se cret \n") == 0
    assert store.users()[-1].nt_hash == nt_hash("se cret ")
    assert call("passwd", "anna", stdin="x\n") == 0
    assert call("del", "anna") == 0
    assert call("del", "anna") == 1
    assert call("list") == 0 and "bob  uid=2001" in capsys.readouterr().out
    assert call("nonsense") == 2


def test_groups(store):
    store.save_group("family", ["bob", "admin", "bob"], new=True)
    assert store.groups() == {"family": ["admin", "bob"]}
    store.save_share(Share("new", "/mnt/shares/new", groups={"family": "read"}))
    store.delete_user("bob")
    assert store.groups() == {"family": ["admin"]}
    store.delete_group("family")
    assert store.groups() == {} and store.shares()[-1].groups == {}


def test_rejected_groups(store):
    store.save_group("family", [], new=True)
    for name, members, new in [
        ("family", [], True), ("missing", [], False), ("Bad name", [], True), ("x", ["ghost"], True),
    ]:
        with pytest.raises(StoreError):
            store.save_group(name, members, new)
    with pytest.raises(StoreError):
        store.delete_group("missing")
    with pytest.raises(StoreError):
        store.save_share(Share("x", "/mnt/shares/x", groups={"missing": "read"}))


@pytest.mark.parametrize("groups", ['[]', '{"a b": []}', '{"a": "bob"}', '{"a": [1]}'])
def test_bad_groups_in_file(groups):
    with pytest.raises(StoreError):
        parse_groups('{"shares": [], "groups": ' + groups + "}")


def test_highest_access_wins():
    share = Share("s", "/mnt/s", users={"a": "write", "b": "read"}, groups={"r": "read", "w": "write", "gone": "write"})
    result = expand_groups([share], {"r": ["a", "c", "d"], "w": ["b", "d"]})[0]
    assert result.users == {"a": "write", "b": "write", "c": "read", "d": "write"}


def test_recycle_settings_default_and_round_trip(store):
    assert all(share.recycle and share.recycle_days == 0 for share in store.shares())
    store.save_share(Share("bin", "/mnt/shares/bin", guest="read", recycle_days=30))
    store.save_share(Share("nobin", "/mnt/shares/nobin", guest="read", recycle=False))
    shares = {share.name: share for share in store.shares()}
    assert (shares["bin"].recycle, shares["bin"].recycle_days) == (True, 30)
    assert shares["nobin"].recycle is False


def test_old_private_folders_setting_is_ignored(store, tmp_path):
    (tmp_path / "shares.json").write_text(
        '{"settings": {"admins": ["admin"], "private_folders": ["/mnt/public"]},'
        ' "shares": [{"name": "p", "path": "/mnt/public", "guest": "read"}]}'
    )
    assert store.settings() == Settings(admins=["admin"])
    assert [share.name for share in store.shares()] == ["p"]
    store.save_settings(store.settings())
    assert "private_folders" not in (tmp_path / "shares.json").read_text()


def test_settings_defaults_and_round_trip(store, tmp_path):
    (tmp_path / "shares.json").write_text('{"shares": []}')
    assert store.settings() == Settings()
    store.save_settings(Settings(admins=["bob", "admin", "bob"], workgroup="HOME", server_string="Files (home)"))
    assert store.settings() == Settings(["admin", "bob"], "HOME", "Files (home)")
    store.save_share(Share("x", "/mnt/shares/x", guest="read"))  # other changes keep the settings
    assert store.settings().workgroup == "HOME"


@pytest.mark.parametrize("changes", [
    {"admins": ["Bad Name"]}, {"admins": "admin"}, {"workgroup": ""},
    {"workgroup": "x" * 16}, {"workgroup": "a b"}, {"workgroup": "a\nb"}, {"server_string": ""},
    {"server_string": "%h"}, {"server_string": "a\nb"}, {"server_string": "x" * 61},
])
def test_rejected_settings(store, changes):
    with pytest.raises(StoreError):
        store.save_settings(Settings(**changes))


def test_settings_need_known_admins(store):
    with pytest.raises(StoreError, match="Unknown user"):
        store.save_settings(Settings(admins=["ghost"]))


def test_bad_settings_in_file(store, tmp_path):
    for text in ('{"settings": [], "shares": []}', '{"settings": {"x": 1}, "shares": []}',
                 '{"settings": {"workgroup": "a b"}, "shares": []}'):
        (tmp_path / "shares.json").write_text(text)
        with pytest.raises(StoreError):
            store.shares()


def test_deleted_user_is_no_longer_admin(store):
    store.save_settings(Settings(admins=["admin", "bob"]))
    store.delete_user("bob")
    assert store.settings().admins == ["admin"]


def test_rename_user_keeps_everything(store):
    store.save_group("family", ["bob", "admin"], new=True)
    store.save_share(Share("photos", "/mnt/shares/photos", users={"bob": "read"}, groups={"family": "write"}))
    store.save_settings(Settings(admins=["admin", "bob"]))
    before = next(user for user in store.users() if user.name == "bob")
    store.rename_user("bob", "robert")
    after = next(user for user in store.users() if user.name == "robert")
    assert (after.uid, after.nt_hash, after.flags) == (before.uid, before.nt_hash, before.flags)
    assert [user.name for user in store.users()] == ["admin", "robert"]
    shares = {share.name: share for share in store.shares()}
    assert shares["usb"].users == {"robert": "write"} and shares["photos"].users == {"robert": "read"}
    assert store.groups() == {"family": ["admin", "robert"]}
    assert store.settings().admins == ["admin", "robert"]


@pytest.mark.parametrize("old, new, error", [
    ("bob", "admin", "already exists"), ("ghost", "x", "doesn't exist"), ("bob", "Bad Name", "lowercase"),
    ("bob", "root", "system account"), ("bob", "bob", "already exists"),
])
def test_rename_user_refused(store, old, new, error):
    with pytest.raises(StoreError, match=error):
        store.rename_user(old, new)
    assert [user.name for user in store.users()] == ["admin", "bob"]


def test_rename_group(store):
    store.save_group("family", ["bob"], new=True)
    store.save_group("other", [], new=True)
    store.save_share(Share("photos", "/mnt/shares/photos", groups={"family": "read", "other": "write"}))
    store.rename_group("family", "home")
    assert list(store.groups()) == ["home", "other"] and store.groups()["home"] == ["bob"]
    assert store.shares()[-1].groups == {"home": "read", "other": "write"}
    for old, new, error in [("home", "other", "already exists"), ("nope", "x", "doesn't exist"),
                            ("home", "Bad Name", "Group names")]:
        with pytest.raises(StoreError, match=error):
            store.rename_group(old, new)


def test_new_install_starts_empty(tmp_path):
    store = Store(tmp_path)
    with pytest.raises(StoreError, match="Can't read"):
        store.users()
    store.create_missing()
    assert (store.users(), store.shares(), store.groups(), store.settings()) == ([], [], {}, Settings())
    store.add_user("admin", "secret")
    store.create_missing()  # existing files are kept
    assert [user.name for user in store.users()] == ["admin"] and store.shares() == []


def test_cli_on_a_new_install(tmp_path, monkeypatch):
    import io

    monkeypatch.setattr("sys.stdin", io.StringIO("secret\n"))
    assert cli(["add", "admin"], Store(tmp_path)) == 0
    assert [user.name for user in Store(tmp_path).users()] == ["admin"]
