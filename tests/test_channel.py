import json
import threading

import pytest

from app import channel
from app.channel import Requester, Responder


@pytest.fixture
def dirs(tmp_path):
    users, status = tmp_path / "users", tmp_path / "status"
    users.mkdir(), status.mkdir()
    return users, status


def test_request_and_answer(dirs):
    def fail(_request):
        raise RuntimeError("smbstatus failed")

    responder = Responder(*dirs, {"echo": lambda request: {"got": request["value"]}, "fail": fail})
    requester = Requester(*dirs, timeout=5)
    stop = threading.Event()

    def serve():
        while not stop.is_set():
            responder.poll()
            stop.wait(0.02)

    thread = threading.Thread(target=serve)
    thread.start()
    try:
        assert requester.ask("echo", value=3) == {"got": 3}
        assert requester.ask("fail") == {"error": "smbstatus failed"}
        assert requester.ask("nope") == {"error": "Unknown request."}
    finally:
        stop.set()
        thread.join()


def test_each_request_is_answered_once(dirs):
    users, status = dirs
    calls = []
    responder = Responder(users, status, {"x": lambda request: calls.append(1) or {}})
    responder.poll()  # nothing asked yet
    (users / channel.REQUEST_FILE).write_text(json.dumps({"id": "1", "op": "x"}))
    responder.poll()
    responder.poll()
    (users / channel.REQUEST_FILE).write_text("broken")
    responder.poll()
    assert calls == [1] and json.loads((status / channel.ANSWER_FILE).read_text()) == {"id": "1"}


def test_no_answer(dirs):
    assert "didn't answer" in Requester(*dirs, timeout=0.2).ask("x")["error"]
