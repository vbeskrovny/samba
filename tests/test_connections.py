from app.connections import summarize

STATUS = {
    "sessions": {
        "1": {"session_id": "1", "server_id": {"pid": "10"}, "username": "bob",
              "remote_machine": "192.0.2.5", "session_dialect": "SMB3_11", "creation_time": "t"},
        "2": {"session_id": "2", "server_id": {"pid": "11"}, "username": "nobody",
              "remote_machine": "192.0.2.6", "session_dialect": "SMB3_02"},
    },
    "tcons": {
        "a": {"session_id": "1", "service": "usb"},
        "b": {"session_id": "1", "service": "media"},
        "c": {"session_id": "2", "service": "public"},
    },
    "open_files": {
        "/mnt/usb/./": {"service_path": "/mnt/usb", "filename": ".", "opens": {"x": {"server_id": {"pid": "10"}}}},
        "/mnt/usb/a": {"service_path": "/mnt/usb", "filename": "a.mkv",
                       "opens": {"y": {"server_id": {"pid": "10"}}, "z": {"server_id": {"pid": "99"}}}},
    },
}


def test_summarize():
    result = summarize(STATUS)
    assert result["sessions"] == [
        {"user": "bob", "machine": "192.0.2.5", "protocol": "SMB3_11", "since": "t", "shares": ["media", "usb"]},
        {"user": "guest", "machine": "192.0.2.6", "protocol": "SMB3_02", "since": "", "shares": ["public"]},
    ]
    assert result["files"] == [
        {"folder": "/mnt/usb", "name": "", "users": ["bob"]},
        {"folder": "/mnt/usb", "name": "a.mkv", "users": ["bob", "unknown"]},
    ]


def test_summarize_empty():
    assert summarize({"sessions": {}, "tcons": {}, "open_files": {}}) == {"sessions": [], "files": []}
    assert summarize({}) == {"sessions": [], "files": []}
