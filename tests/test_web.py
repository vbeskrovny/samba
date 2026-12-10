import json
import re

import pytest

from app import web
from app.store import nt_hash

PASSWORD = "password"


class FakeChannel:
    """Answers like the samba container would."""

    def __init__(self):
        self.asked = []
        self.answers = {}

    def ask(self, op, **fields):
        self.asked.append((op, fields))
        return self.answers.get(op, {"path": fields.get("path"), "folders": [], "more": False})


@pytest.fixture
def channel():
    return FakeChannel()


@pytest.fixture
def client(store, tmp_path, monkeypatch, channel):
    monkeypatch.setattr(web, "FAILED_LOGIN_DELAY", 0)
    return web.create_app(store, tmp_path / "status.json", {"admin", "ghost"}, channel).test_client()


def post(client, url, page="/login", **data):
    html = client.get(page, follow_redirects=True).text
    token = re.search(r'name="csrf" value="([^"]+)"', html)[1]
    return client.post(url, data={"csrf": token, **data})


@pytest.fixture
def admin(client):
    assert post(client, "/login", name="admin", password=PASSWORD).location == "/users"
    return client


@pytest.mark.parametrize("url", ["/", "/users", "/shares", "/shares/new", "/shares/usb", "/status"])
def test_pages_need_login(client, url):
    assert client.get(url).location == "/login"


def test_changes_need_login(client, store):
    assert post(client, "/users/bob/delete").location == "/login"
    assert len(store.users()) == 2


@pytest.mark.parametrize("name, password", [
    ("admin", "nope"), ("admin", ""), ("bob", PASSWORD), ("ghost", PASSWORD), ("", ""),
])
def test_rejected_logins(client, name, password):
    assert "Wrong name or password" in post(client, "/login", name=name, password=password).text
    assert client.get("/users").location == "/login"


def test_disabled_user_cannot_log_in(client, store):
    text = store.users_file.read_text()
    store.users_file.write_text(text.replace("[U          ]", "[DU         ]", 1))
    assert "Wrong name or password" in post(client, "/login", name="admin", password=PASSWORD).text


def test_changed_password_or_deleted_user_ends_session(admin, store):
    store.set_password("admin", "new")
    assert admin.get("/users").location == "/login"
    assert post(admin, "/login", name="admin", password="new").location == "/users"
    store.delete_user("admin")
    assert admin.get("/users").location == "/login"


def test_cannot_delete_own_user(admin, store):
    post(admin, "/users/admin/delete", "/users")
    assert len(store.users()) == 2


def test_post_needs_csrf_token(admin, store):
    assert admin.post("/users/bob/delete").status_code == 400
    assert admin.post("/users/bob/delete", data={"csrf": "x"}).status_code == 400
    assert len(store.users()) == 2


def test_manage_users(admin, store):
    post(admin, "/users", "/users", name="anna", password="pw", confirm="pw")
    assert store.users()[-1].name == "anna"
    post(admin, "/users/anna/password", "/users", password="new", confirm="typo")
    assert store.users()[-1].nt_hash == nt_hash("pw")
    assert "match" in admin.get("/users").text
    post(admin, "/users/anna/password", "/users", password="new", confirm="new")
    assert store.users()[-1].nt_hash == nt_hash("new")
    post(admin, "/users/anna/delete", "/users")
    assert len(store.users()) == 2
    assert nt_hash("password") not in admin.get("/users").text


def test_manage_shares(admin, store):
    form = {"name": "photos", "path": "/mnt/shares/photos", "access": "users", "guest": "write",
            "user-bob": "read", "user-admin": "none", "browseable": "on"}
    post(admin, "/shares/new", "/shares/new", **form)
    share = store.shares()[-1]
    assert (share.guest, share.users, share.browseable) == (None, {"bob": "read"}, True)
    post(admin, "/shares/photos", "/shares/photos", **{**form, "access": "everyone"})
    assert (store.shares()[-1].guest, store.shares()[-1].users) == ("write", {})
    response = post(admin, "/shares/photos", "/shares/photos", **{**form, "path": "etc"})
    assert "must be a full path" in response.text
    post(admin, "/shares/photos/delete", "/shares")
    assert len(store.shares()) == 3
    assert admin.get("/shares/photos").status_code == 404


def test_status(admin, store, tmp_path):
    def status(**data):
        (tmp_path / "status.json").write_text(json.dumps(data))
        return admin.get("/status").json

    assert admin.get("/status").json["state"] == "pending"
    assert status(digest="old", error=None)["state"] == "pending"
    assert status(digest=store.digest(), error="bad") == {"state": "failed", "messages": ["bad"]}
    assert status(digest=store.digest(), error=None, warnings=["w"]) == {"state": "applied", "messages": ["w"]}


def test_broken_data_shows_message(admin, store):
    store.shares_file.write_text("{")
    response = admin.get("/shares")
    assert response.status_code == 500 and "shares.json is not valid" in response.text


def test_manage_groups(admin, store):
    post(admin, "/groups", "/groups", name="family", member=["bob", "admin"])
    post(admin, "/groups/family", "/groups", member=["bob"])
    assert store.groups() == {"family": ["bob"]}
    post(admin, "/shares/new", "/shares/new", name="photos", path="/mnt/shares/photos", access="users",
         **{"group-family": "read", "user-bob": "none"})
    assert (store.shares()[-1].groups, store.shares()[-1].users) == ({"family": "read"}, {})
    assert "usb, photos" in admin.get("/users").text
    assert "off, no users" not in admin.get("/shares").text
    post(admin, "/groups/family/delete", "/groups")
    assert store.groups() == {}
    assert "off, no users" in admin.get("/shares").text


def test_folders_need_login(client):
    assert client.get("/folders?path=/mnt").location == "/login"


def test_folders_ask_the_samba_container(admin, channel):
    assert admin.get("/folders?path=/mnt/usb").json["path"] == "/mnt/usb"
    assert admin.get("/folders").json["path"] == "/mnt"
    channel.answers["mkdir"] = {"error": "x already exists."}
    assert post(admin, "/folders/new", "/shares/new", path="/mnt/shares", name=" x ").json["error"]
    assert channel.asked[-1] == ("mkdir", {"path": "/mnt/shares", "name": "x"})
    assert admin.post("/folders/new", data={"path": "/mnt/shares", "name": "y"}).status_code == 400


def test_folder_browser_on_forms(admin):
    assert "data-folder-input" in admin.get("/shares/new").text


def test_connections_page(admin, channel):
    channel.answers["connections"] = {
        "sessions": [{"user": "bob", "machine": "192.0.2.5", "protocol": "SMB3_11", "since": "", "shares": ["usb"]}],
        "files": [{"folder": "/mnt/usb", "name": "a.mkv", "users": ["bob"]}],
    }
    page = admin.get("/connections").text
    assert "192.0.2.5" in page and "a.mkv" in page and "would interrupt" in page
    channel.answers["connections"] = {"sessions": [], "files": []}
    assert "No open files. Restarting" in admin.get("/connections").text
    channel.answers["connections"] = {"error": "The samba container didn't answer. Is it running?"}
    assert "didn&#39;t answer" in admin.get("/connections").text


def test_gui_admins_replace_the_fallback(client, store):
    # ghost is in GUI_ADMINS but no Samba user; admin logs in through GUI_ADMINS.
    assert post(client, "/login", name="admin", password=PASSWORD).location == "/users"
    assert "No GUI admin is set here yet" in client.get("/users").text
    post(client, "/users/bob/admin", "/users", admin="on")
    assert store.settings().admins == ["admin", "bob"]  # the first one keeps whoever did it
    post(client, "/users/admin/admin", "/users", admin="off")
    assert "own admin rights" in client.get("/users").text and "admin" in store.settings().admins
    post(client, "/users/bob/admin", "/users", admin="off")
    assert store.settings().admins == ["admin"]
    store.save_settings(store.settings().__class__(admins=["bob"]))
    assert client.get("/users").location == "/login"  # admin isn't on the list anymore
    assert "Wrong name" in post(client, "/login", name="admin", password=PASSWORD).text
    assert post(client, "/login", name="bob", password=PASSWORD).location == "/users"


def test_keep_one_admin(admin, store):
    from app.store import Settings
    store.save_settings(Settings(admins=["admin"]))
    post(admin, "/users/bob/admin", "/users", admin="off")
    assert store.settings().admins == ["admin"]


def test_server_settings(admin, store):
    post(admin, "/settings", "/settings", workgroup="HOME", server_string="Files")
    assert (store.settings().workgroup, store.settings().server_string) == ("HOME", "Files")
    response = post(admin, "/settings", "/settings", workgroup="bad name", server_string="Files")
    assert response.location == "/settings" and "workgroup uses" in admin.get("/settings").text


def test_any_folder_can_be_shared_with_everyone(admin, store):
    form = {"name": "drive", "path": "/mnt/usb/disk", "access": "everyone", "guest": "write", "browseable": "on"}
    post(admin, "/shares/new", "/shares", **form)
    post(admin, "/shares/new", "/shares", **{**form, "name": "etc", "path": "/etc", "guest": "read"})
    assert {share.name: (share.path, share.guest) for share in store.shares()}.items() >= {
        "drive": ("/mnt/usb/disk", "write"), "etc": ("/etc", "read")}.items()
    assert "Private folders" not in admin.get("/settings").text


def test_recycle_settings_in_form(admin, store):
    form = {"name": "photos", "path": "/mnt/shares/photos", "access": "everyone", "guest": "read",
            "recycle": "on", "recycle_days": "30"}
    post(admin, "/shares/new", "/shares/new", **form)
    assert (store.shares()[-1].recycle, store.shares()[-1].recycle_days) == (True, 30)
    post(admin, "/shares/photos", "/shares/photos", **{**form, "recycle_days": ""})
    assert store.shares()[-1].recycle_days == 0
    post(admin, "/shares/photos", "/shares/photos", **{k: v for k, v in form.items() if k != "recycle"})
    assert (store.shares()[-1].recycle, store.shares()[-1].recycle_days) == (False, 0)
    for days in ("-1", "1.5", "x", "4000", "²"):
        response = post(admin, "/shares/photos", "/shares/photos", **{**form, "recycle_days": days})
        assert "days" in response.text and store.shares()[-1].recycle is False


def test_empty_bin_request_and_result(admin, store, tmp_path):
    from app import recycle
    post(admin, "/shares/usb/empty", "/shares")
    assert "usb" in json.loads((tmp_path / recycle.REQUEST_FILE).read_text())
    assert post(admin, "/shares/nope/empty", "/shares").status_code == 404
    (tmp_path / recycle.RESULT_FILE).write_text(json.dumps({
        "shares": {"usb": {"time": 0, "manual": True, "removed": 3, "freed": 2048, "failed": 0}},
        "running": ["public"],
    }))
    page = admin.get("/shares").text
    assert "Emptied 1970-01-01 00:00 UTC: 3 file(s), 2.0 KB" in page and "Emptying" in page


@pytest.mark.parametrize("number, text", [(0, "0 bytes"), (1023, "1023 bytes"), (1536, "1.5 KB"),
                                          (5 * 1024 ** 3, "5.0 GB"), (3 * 1024 ** 4, "3072.0 GB")])
def test_size(number, text):
    assert web.size(number) == text


def test_rename_user(admin, store):
    post(admin, "/users/bob/rename", "/users", new_name="robert")
    assert [user.name for user in store.users()] == ["admin", "robert"]
    post(admin, "/users/robert/rename", "/users", new_name="admin")
    assert "already exists" in admin.get("/users").text


def test_rename_yourself_stays_logged_in(admin, store):
    from app.store import Settings
    store.save_settings(Settings(admins=["admin"]))
    post(admin, "/users/admin/rename", "/users", new_name="boss")
    assert store.settings().admins == ["boss"]
    assert admin.get("/users").status_code == 200
    admin.post("/logout", data={"csrf": re.search(r'name="csrf" value="([^"]+)"', admin.get("/users").text)[1]})
    assert post(admin, "/login", name="boss", password=PASSWORD).location == "/users"


def test_rename_group_page(admin, store):
    post(admin, "/groups", "/groups", name="family", member=["bob"])
    post(admin, "/groups/family/rename", "/groups", new_name="home")
    assert store.groups() == {"home": ["bob"]}
    assert 'action="/groups/home/rename"' in admin.get("/groups").text


def test_hidden_panels_stay_hidden(client):
    css = client.get("/static/style.css").text
    assert "[hidden] { display: none !important; }" in css
