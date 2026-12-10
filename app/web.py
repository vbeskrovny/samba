"""Web GUI for Samba users and shares."""

import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

from flask import Flask, abort, flash, redirect, render_template, request, session, url_for

from .channel import Requester
from .nthash import nt_hash
from .recycle import read_results, request_empty
from .store import (
    MAX_RECYCLE_DAYS, READ, WRITE, Share, Store, StoreError, User, expand_groups,
)

FAILED_LOGIN_DELAY = 1.0
PUBLIC_ENDPOINTS = {"login", "static"}


def sync_status(store: Store, status_file: Path) -> dict:
    """Compare what is on disk with what the samba container last applied."""
    try:
        status = json.loads(status_file.read_text("utf-8"))
    except (OSError, ValueError):
        return {"state": "pending", "messages": []}
    try:
        current = store.digest()
    except StoreError as error:
        return {"state": "failed", "messages": [str(error)]}
    if status.get("digest") != current:
        return {"state": "pending", "messages": []}
    if status.get("error"):
        return {"state": "failed", "messages": [status["error"]]}
    return {"state": "applied", "messages": status.get("warnings", [])}


def share_from_form(form) -> Share:
    access = form.get("access", "")
    if access not in ("everyone", "users"):
        raise StoreError("Choose who can use the share.")

    def levels(prefix: str) -> dict[str, str]:
        if access == "everyone":
            return {}
        return {
            key.removeprefix(prefix): level
            for key, level in form.items()
            if key.startswith(prefix) and level != "none"
        }

    recycle = form.get("recycle") == "on"
    days = form.get("recycle_days", "0").strip() or "0"
    if not days.isascii() or not days.isdigit() or len(days) > 5:
        raise StoreError("Enter the number of days as a whole number, or 0 to keep deleted files.")

    return Share(
        name=form.get("name", "").strip(),
        path=form.get("path", "").strip().rstrip("/"),
        guest=form.get("guest", READ) if access == "everyone" else None,
        users=levels("user-"),
        groups=levels("group-"),
        browseable=form.get("browseable") == "on",
        comment=form.get("comment", "").strip(),
        recycle=recycle,
        recycle_days=int(days) if recycle else 0,
    )


def size(number: int) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if number < 1024 or unit == "GB":
            return f"{number:.0f} {unit}" if unit == "bytes" else f"{number:.1f} {unit}"
        number /= 1024
    return ""


def create_app(
    store: Store, status_file: Path, fallback_admins: set[str], channel: Requester | None = None
) -> Flask:
    """`fallback_admins` (GUI_ADMINS) may log in only while no admin is set in the GUI."""
    app = Flask(__name__)
    channel = channel or Requester(store.folder, status_file.parent)
    app.config.update(
        SECRET_KEY=secrets.token_bytes(32),
        SESSION_COOKIE_NAME="samba_gui",
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        MAX_CONTENT_LENGTH=64 * 1024,
    )
    login_lock = threading.Lock()

    def admins() -> set[str]:
        return set(store.settings().admins) or fallback_admins

    def find_admin(name: str) -> User | None:
        """An enabled Samba user who is on the admin list."""
        allowed = admins()
        return next(
            (user for user in store.users()
             if user.name == name and name in allowed and "D" not in user.flags),
            None,
        )

    def fingerprint(user: User) -> str:
        return hmac.new(app.secret_key, user.line().encode(), hashlib.sha256).hexdigest()

    def csrf_token() -> str:
        return session.setdefault("csrf", secrets.token_urlsafe(32))

    app.jinja_env.globals.update(csrf_token=csrf_token, READ=READ, WRITE=WRITE, MAX_RECYCLE_DAYS=MAX_RECYCLE_DAYS)
    app.jinja_env.filters["size"] = size
    app.jinja_env.filters["utc"] = lambda stamp: time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(stamp))

    @app.before_request
    def guard():
        if request.method == "POST":
            sent = request.form.get("csrf", "")
            if not hmac.compare_digest(sent.encode(), session.get("csrf", "").encode()) or not sent:
                abort(400, "This page expired. Go back, reload it and try again.")
        if request.endpoint in PUBLIC_ENDPOINTS:
            return None
        # A changed password or a deleted user ends the session.
        user = find_admin(session.get("user", ""))
        if user is None or session.get("login") != fingerprint(user):
            return redirect(url_for("login"))
        return None

    @app.after_request
    def headers(response):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; form-action 'self'; base-uri 'none'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if request.endpoint != "static":
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.context_processor
    def status_for_page():
        return {"status": sync_status(store, status_file)} if session.get("login") else {}

    @app.errorhandler(StoreError)
    def store_error(error):
        return render_template("error.html", message=str(error)), 500

    @app.errorhandler(400)
    @app.errorhandler(404)
    def http_error(error):
        return render_template("error.html", message=error.description), error.code

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            # One attempt at a time, with a pause after each failure.
            if not login_lock.acquire(timeout=5):
                flash("Too many login attempts. Try again in a moment.", "error")
                return render_template("login.html"), 429
            try:
                user = find_admin(request.form.get("name", "").strip())
                given = nt_hash(request.form.get("password", "")[:127])
                if user and hmac.compare_digest(user.nt_hash.upper(), given):
                    session.clear()
                    session.permanent = True
                    session.update(user=user.name, login=fingerprint(user))
                    return redirect(url_for("users"))
                time.sleep(FAILED_LOGIN_DELAY)
            finally:
                login_lock.release()
            flash("Wrong name or password, or this user is not a GUI admin.", "error")
        return render_template("login.html")

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    @app.get("/")
    def index():
        return redirect(url_for("users"))

    @app.get("/status")
    def status():
        return sync_status(store, status_file)

    def change(action, message: str, target: str):
        """Run a change and report the result on the next page."""
        try:
            action()
            flash(message, "ok")
        except StoreError as error:
            flash(str(error), "error")
        return redirect(url_for(target))

    def new_password() -> str:
        password = request.form.get("password", "")
        if password != request.form.get("confirm", ""):
            raise StoreError("The passwords don't match.")
        return password

    @app.get("/users")
    def users():
        shares = expand_groups(store.shares(), store.groups())
        rows = [
            (user.name, [share.name for share in shares if not share.guest and user.name in share.users])
            for user in store.users()
        ]
        return render_template("users.html", rows=rows, admins=set(store.settings().admins))

    @app.post("/users")
    def add_user():
        name = request.form.get("name", "").strip()
        return change(lambda: store.add_user(name, new_password()), f"Added {name}.", "users")

    @app.post("/users/<name>/password")
    def set_password(name):
        return change(
            lambda: store.set_password(name, new_password()), f"Changed the password for {name}.", "users"
        )

    @app.post("/users/<name>/admin")
    def set_admin(name):
        make_admin = request.form.get("admin") == "on"
        if name == session["user"] and not make_admin:
            flash("You can't take away your own admin rights. Ask another admin.", "error")
            return redirect(url_for("users"))

        def save():
            settings = store.settings()
            # The first admin set here replaces GUI_ADMINS, so keep the person doing it.
            current = settings.admins or [session["user"]]
            others = [admin for admin in current if admin != name]
            if not make_admin and not others:
                raise StoreError("Keep at least one GUI admin.")
            store.save_settings(replace(settings, admins=others + [name] if make_admin else others))

        verb = "can now" if make_admin else "can no longer"
        return change(save, f"{name} {verb} use this GUI.", "users")

    @app.post("/users/<name>/rename")
    def rename_user(name):
        new = request.form.get("new_name", "").strip()
        try:
            store.rename_user(name, new)
        except StoreError as error:
            flash(str(error), "error")
            return redirect(url_for("users"))
        if session["user"] == name:
            # Stay logged in under the new name.
            renamed = next(user for user in store.users() if user.name == new)
            session.update(user=new, login=fingerprint(renamed))
        flash(f"Renamed {name} to {new}. They log in with the new name and the same password.", "ok")
        return redirect(url_for("users"))

    @app.post("/users/<name>/delete")
    def delete_user(name):
        if name == session["user"]:
            flash("You can't delete the user you are logged in with.", "error")
            return redirect(url_for("users"))
        return change(lambda: store.delete_user(name), f"Deleted {name}.", "users")

    @app.get("/groups")
    def groups():
        names = [user.name for user in store.users()]
        used = {
            group: [share.name for share in store.shares() if not share.guest and group in share.groups]
            for group in store.groups()
        }
        return render_template("groups.html", groups=store.groups(), names=names, used=used)

    @app.post("/groups")
    def add_group():
        name, members = request.form.get("name", "").strip(), request.form.getlist("member")
        return change(lambda: store.save_group(name, members, new=True), f"Added the group {name}.", "groups")

    @app.post("/groups/<name>")
    def edit_group(name):
        members = request.form.getlist("member")
        return change(lambda: store.save_group(name, members), f"Saved the group {name}.", "groups")

    @app.post("/groups/<name>/rename")
    def rename_group(name):
        new = request.form.get("new_name", "").strip()
        return change(lambda: store.rename_group(name, new), f"Renamed the group {name} to {new}.", "groups")

    @app.post("/groups/<name>/delete")
    def delete_group(name):
        return change(lambda: store.delete_group(name), f"Deleted the group {name}.", "groups")

    @app.get("/shares")
    def shares():
        shares = store.shares()
        rows = zip(shares, expand_groups(shares, store.groups()))
        return render_template("shares.html", rows=rows, recycle=read_results(status_file.parent))

    def share_form(share: Share, replaces: str | None):
        if request.method == "POST":
            try:
                share = share_from_form(request.form)
                store.save_share(share, replaces)
                flash(f"Saved {share.name}.", "ok")
                return redirect(url_for("shares"))
            except StoreError as error:
                flash(str(error), "error")
        names = [user.name for user in store.users()]
        return render_template("share_form.html", share=share, replaces=replaces, names=names, groups=store.groups())

    @app.route("/shares/new", methods=["GET", "POST"])
    def new_share():
        return share_form(Share(name="", path="/mnt/usb/"), None)

    @app.route("/shares/<name>", methods=["GET", "POST"])
    def edit_share(name):
        share = next((share for share in store.shares() if share.name == name), None)
        if share is None:
            abort(404, "This share doesn't exist.")
        return share_form(share, name)

    @app.get("/folders")
    def folders():
        return channel.ask("list", path=request.args.get("path", "/mnt"))

    @app.post("/folders/new")
    def new_folder():
        return channel.ask("mkdir", path=request.form.get("path", ""), name=request.form.get("name", "").strip())

    @app.get("/connections")
    def connections():
        return render_template("connections.html", data=channel.ask("connections"))

    @app.get("/settings")
    def settings():
        return render_template("settings.html", settings=store.settings())

    @app.post("/settings")
    def save_server():
        def save():
            store.save_settings(replace(
                store.settings(),
                workgroup=request.form.get("workgroup", "").strip(),
                server_string=request.form.get("server_string", "").strip(),
            ))
        return change(save, "Saved the server settings.", "settings")

    @app.post("/shares/<name>/empty")
    def empty_bin(name):
        if not any(share.name == name for share in store.shares()):
            abort(404, "This share doesn't exist.")
        request_empty(store.folder, name)
        flash(f"Emptying the recycle bin of {name}. Reload the page in a moment to see the result.", "ok")
        return redirect(url_for("shares"))

    @app.post("/shares/<name>/delete")
    def delete_share(name):
        return change(
            lambda: store.delete_share(name), f"Deleted {name}. Its files are still on disk.", "shares"
        )

    return app


def main() -> None:
    from waitress import serve

    store = Store(os.environ.get("USERS_DIR", "/data/users"))
    store.create_missing()
    status_file = Path(os.environ.get("STATUS_DIR", "/data/status")) / "status.json"
    admins = set(os.environ.get("GUI_ADMINS", "").replace(",", " ").split())
    serve(create_app(store, status_file, admins), host="0.0.0.0", port=8445, threads=8)


if __name__ == "__main__":
    main()
