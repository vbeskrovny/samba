"""Who is connected and which files are open, from `smbstatus -j`."""

GUEST_NAMES = {"nobody", "smbuser", ""}


def _user(session: dict) -> str:
    name = session.get("username", "")
    return "guest" if name in GUEST_NAMES else name


def summarize(status: dict) -> dict:
    """Sessions with the shares they use, and open files with their user."""
    sessions = status.get("sessions") or {}
    tcons = status.get("tcons") or {}
    by_pid = {str(session.get("server_id", {}).get("pid")): session for session in sessions.values()}

    shares: dict[str, set[str]] = {}
    for tcon in tcons.values():
        shares.setdefault(str(tcon.get("session_id")), set()).add(tcon.get("service", ""))

    rows = [
        {
            "user": _user(session),
            "machine": session.get("remote_machine", ""),
            "protocol": session.get("session_dialect", ""),
            "since": session.get("creation_time", ""),
            "shares": sorted(shares.get(str(session.get("session_id")), set())),
        }
        for session in sessions.values()
    ]
    rows.sort(key=lambda row: (row["user"], row["machine"]))

    files = []
    for entry in (status.get("open_files") or {}).values():
        owners = [by_pid.get(str(handle.get("server_id", {}).get("pid"))) for handle in (entry.get("opens") or {}).values()]
        users = {_user(owner) if owner else "unknown" for owner in owners}
        name = entry.get("filename", "")
        files.append({
            "folder": entry.get("service_path", ""),
            "name": "" if name == "." else name,
            "users": sorted(users),
        })
    files.sort(key=lambda row: (row["folder"], row["name"]))
    return {"sessions": rows, "files": files}
