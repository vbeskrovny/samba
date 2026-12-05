"""Questions from the GUI to the samba container, through two small files.

The GUI can't see the shared files or Samba itself. It writes a request into
the users folder, and the samba container writes the answer into the status
folder. One request at a time; each has a random id.
"""

import json
import secrets
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from .store import write_atomic

REQUEST_FILE = "request.json"
ANSWER_FILE = "answer.json"

Handler = Callable[[dict], dict]


class Responder:
    """Samba side: answers a waiting request with the handler for its "op"."""

    def __init__(self, users_dir: Path, status_dir: Path, handlers: dict[str, Handler]):
        self.request_file = users_dir / REQUEST_FILE
        self.answer_file = status_dir / ANSWER_FILE
        self.handlers = handlers
        self.answered: str | None = None

    def poll(self) -> None:
        try:
            request = json.loads(self.request_file.read_text("utf-8"))
            request_id = str(request["id"])
        except (OSError, ValueError, KeyError, TypeError):
            return
        if request_id == self.answered:
            return
        self.answered = request_id
        handler = self.handlers.get(request.get("op"))
        try:
            answer = handler(request) if handler else {"error": "Unknown request."}
        except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as error:
            answer = {"error": str(error)}
        write_atomic(self.answer_file, json.dumps({**answer, "id": request_id}))


class Requester:
    """GUI side: sends a request and waits for its answer."""

    def __init__(self, users_dir: Path, status_dir: Path, timeout: float = 6.0):
        self.request_file = users_dir / REQUEST_FILE
        self.answer_file = status_dir / ANSWER_FILE
        self.timeout = timeout
        self.lock = threading.Lock()

    def ask(self, op: str, **fields) -> dict:
        if not self.lock.acquire(timeout=self.timeout):
            return {"error": "The samba container is busy. Try again."}
        try:
            request_id = secrets.token_hex(8)
            write_atomic(self.request_file, json.dumps({**fields, "op": op, "id": request_id}), 0o644)
            deadline = time.monotonic() + self.timeout
            while time.monotonic() < deadline:
                try:
                    answer = json.loads(self.answer_file.read_text("utf-8"))
                    if answer.get("id") == request_id:
                        answer.pop("id")
                        return answer
                except (OSError, ValueError):
                    pass
                time.sleep(0.1)
            return {"error": "The samba container didn't answer. Is it running?"}
        finally:
            self.lock.release()
