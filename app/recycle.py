"""Emptying the recycle bins (.deleted folders), by hand or after some days.

The GUI can't see the files. It writes a request, and the samba container
does the deleting in a background thread, so Samba keeps being updated.

The age of a deleted file counts from when the cleanup first saw it in the
recycle bin. Samba keeps a file's own dates when it moves it there, so they
can't be used, and changing them would show wrong dates after a restore.
"""

import fcntl
import json
import os
import queue
import secrets
import threading
import time
from pathlib import Path

from .store import Share, is_inside, write_atomic

BIN = ".deleted"
REQUEST_FILE = "empty-request.json"
RESULT_FILE = "recycle.json"
CLEAN_SECONDS = 6 * 3600
REQUEST_MAX_AGE = 600
DAY = 86400


def bin_of(share_path: str) -> Path | None:
    """The share's recycle bin, if it is a real folder inside the share."""
    folder = os.path.join(share_path, BIN)
    if os.path.islink(folder) or not os.path.isdir(folder):
        return None
    if not is_inside(os.path.realpath(folder), os.path.realpath(share_path)):
        return None
    return Path(folder)


def files_in(folder: Path) -> dict[str, int]:
    """Files and symlinks below `folder` with their size, without following links."""
    found = {}
    for top, dirs, files in os.walk(folder):
        for name in files + [name for name in dirs if os.path.islink(os.path.join(top, name))]:
            path = os.path.join(top, name)
            try:
                found[os.path.relpath(path, folder)] = os.lstat(path).st_size
            except OSError:
                pass
    return found


def remove(folder: Path, names: list[str]) -> tuple[int, int, int]:
    """Delete these files, then empty folders. Returns (removed, bytes, failed)."""
    removed = freed = failed = 0
    for name in names:
        path = folder / name
        try:
            size = path.lstat().st_size
            path.unlink()
            removed, freed = removed + 1, freed + size
        except FileNotFoundError:
            pass
        except OSError:
            failed += 1
    for top, dirs, _files in os.walk(folder, topdown=False):
        for name in dirs:
            path = os.path.join(top, name)
            if not os.path.islink(path):
                try:
                    os.rmdir(path)
                except OSError:
                    pass  # not empty
    return removed, freed, failed


def clean(share: Share, seen: dict[str, float], now: float, everything: bool) -> tuple[dict, dict[str, float]]:
    """Empty one recycle bin. Returns the result and the files still kept."""
    result = {"time": int(now), "manual": everything, "removed": 0, "freed": 0, "failed": 0}
    folder = bin_of(share.path)
    if folder is None:
        return result, {}
    first_seen = {name: seen.get(name, now) for name in files_in(folder)}
    limit = now - share.recycle_days * DAY
    old = [name for name, since in first_seen.items() if everything or since <= limit]
    result["removed"], result["freed"], result["failed"] = remove(folder, old)
    kept = {name: since for name, since in first_seen.items() if os.path.lexists(folder / name)}
    return result, kept


def request_empty(users_dir: Path, share: str) -> None:
    """GUI side: ask the samba container to empty a share's recycle bin."""
    with open(users_dir / ".recycle.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = users_dir / REQUEST_FILE
        try:
            requests = json.loads(path.read_text("utf-8"))
            if not isinstance(requests, dict):
                requests = {}
        except (OSError, ValueError):
            requests = {}
        requests[share] = {"id": secrets.token_hex(8), "time": int(time.time())}
        write_atomic(path, json.dumps(requests), 0o644)


def read_results(status_dir: Path) -> dict:
    """GUI side: the last cleanup of each share, and which ones are running."""
    try:
        data = json.loads((status_dir / RESULT_FILE).read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


class Recycler:
    """Samba side: runs manual and timed cleanups in one background thread."""

    def __init__(self, users_dir: Path, status_dir: Path, state_file: Path):
        self.request_file = users_dir / REQUEST_FILE
        self.result_file = status_dir / RESULT_FILE
        self.state_file = state_file
        self.jobs: queue.Queue = queue.Queue()
        self.lock = threading.Lock()
        self.waiting: set[str] = set()
        self.next_timed = 0.0
        self.state = self._load(state_file, {"seen": {}, "handled": {}})
        self.results = self._load(self.result_file, {}).get("shares", {})
        self.thread: threading.Thread | None = None

    @staticmethod
    def _load(path: Path, default: dict) -> dict:
        try:
            data = json.loads(path.read_text("utf-8"))
            return data if isinstance(data, dict) else default
        except (OSError, ValueError):
            return default

    def _save(self) -> None:
        """Only called with self.lock held."""
        write_atomic(self.state_file, json.dumps(self.state))
        data = {"shares": self.results, "running": sorted(self.waiting)}
        write_atomic(self.result_file, json.dumps(data))

    def _queue(self, share: Share, everything: bool) -> None:
        with self.lock:
            if share.name in self.waiting:
                return
            self.waiting.add(share.name)
            self._save()
        self.jobs.put((share, everything))
        if self.thread is None or not self.thread.is_alive():
            self.thread = threading.Thread(target=self._work, daemon=True)
            self.thread.start()

    def _work(self) -> None:
        while True:
            try:
                share, everything = self.jobs.get(timeout=1)
            except queue.Empty:
                return
            seen = self.state["seen"].get(share.path, {})
            try:
                result, kept = clean(share, seen, time.time(), everything)
            except OSError as error:
                result = {"time": int(time.time()), "manual": everything, "error": str(error)}
                kept = seen
            with self.lock:
                self.waiting.discard(share.name)
                if kept:
                    self.state["seen"][share.path] = kept
                else:
                    self.state["seen"].pop(share.path, None)
                if everything or result.get("removed") or result.get("error"):
                    self.results[share.name] = result
                self._save()
            if result.get("removed") or result.get("error"):
                print(f"recycle: {share.name}: {result}", flush=True)

    def poll(self, shares: dict[str, Share], blocked: set[str] = frozenset()) -> None:
        """Queue new requests from the GUI, and timed cleanups when they are due."""
        try:
            requests = json.loads(self.request_file.read_text("utf-8"))
        except (OSError, ValueError):
            requests = {}
        handled = self.state["handled"]
        for name, request in (requests.items() if isinstance(requests, dict) else []):
            if not isinstance(request, dict) or handled.get(name) == request.get("id"):
                continue
            with self.lock:
                handled[name] = request.get("id")
                self._save()
            sent = request.get("time")
            fresh = isinstance(sent, int) and time.time() - sent < REQUEST_MAX_AGE
            if fresh and name in shares and name not in blocked:
                self._queue(shares[name], everything=True)
        if time.monotonic() >= self.next_timed:
            self.next_timed = time.monotonic() + CLEAN_SECONDS
            for share in shares.values():
                if share.recycle and share.recycle_days and share.name not in blocked:
                    self._queue(share, everything=False)
