import json
import os
import time

import pytest

from app import recycle
from app.recycle import DAY, Recycler, bin_of, clean, read_results, request_empty
from app.store import Share


@pytest.fixture
def share(tmp_path):
    folder = tmp_path / "share"
    (folder / ".deleted" / "docs" / "old").mkdir(parents=True)
    (folder / ".deleted" / "a.txt").write_text("12345")
    (folder / ".deleted" / "docs" / "b.txt").write_text("67")
    (folder / "keep.txt").write_text("x")
    return Share("s", str(folder), users={"a": "write"}, recycle_days=2)


def bin_files(share):
    folder = bin_of(share.path)
    return sorted(str(path.relative_to(folder)) for path in folder.rglob("*"))


def test_bin_must_be_a_real_folder_inside(tmp_path):
    assert bin_of(str(tmp_path)) is None
    os.symlink("/etc", tmp_path / ".deleted")
    assert bin_of(str(tmp_path)) is None


def test_new_files_are_kept_then_removed_after_the_days(share):
    now = time.time()
    result, seen = clean(share, {}, now, everything=False)
    assert result["removed"] == 0 and set(seen) == {"a.txt", "docs/b.txt"}
    result, seen = clean(share, seen, now + 2 * DAY - 10, everything=False)
    assert result["removed"] == 0
    seen["a.txt"] -= DAY  # a.txt was found a day earlier
    result, seen = clean(share, seen, now + 2 * DAY - 10, everything=False)
    assert (result["removed"], result["freed"]) == (1, 5) and set(seen) == {"docs/b.txt"}
    result, seen = clean(share, seen, now + 2 * DAY, everything=False)
    assert result["removed"] == 1 and seen == {}
    assert bin_files(share) == [] and os.path.exists(os.path.join(share.path, "keep.txt"))


def test_empty_everything_without_following_links(share, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "precious").write_text("x")
    os.symlink(outside, os.path.join(share.path, ".deleted", "link"))
    result, seen = clean(share, {}, time.time(), everything=True)
    assert result["removed"] == 3 and seen == {} and bin_files(share) == []
    assert (outside / "precious").exists()


def test_share_without_bin(tmp_path):
    result, seen = clean(Share("s", str(tmp_path), guest="read"), {"x": 1}, time.time(), True)
    assert result["removed"] == 0 and seen == {}


def test_request_empty_keeps_other_requests(tmp_path):
    request_empty(tmp_path, "a")
    request_empty(tmp_path, "b")
    first = json.loads((tmp_path / recycle.REQUEST_FILE).read_text())
    request_empty(tmp_path, "a")
    second = json.loads((tmp_path / recycle.REQUEST_FILE).read_text())
    assert set(second) == {"a", "b"} and second["b"] == first["b"] and second["a"] != first["a"]


def wait_idle(recycler):
    end = time.monotonic() + 10
    while recycler.waiting:
        assert time.monotonic() < end
        time.sleep(0.05)


@pytest.fixture
def dirs(tmp_path):
    for name in ("users", "status", "private"):
        (tmp_path / name).mkdir()
    return tmp_path / "users", tmp_path / "status", tmp_path / "private" / "state.json"


def test_manual_request_is_handled_once(share, dirs):
    users, status, state = dirs
    shares = {"s": share}
    recycler = Recycler(users, status, state)
    recycler.next_timed = float("inf")
    request_empty(users, "s")
    recycler.poll(shares)
    wait_idle(recycler)
    assert bin_files(share) == []
    result = read_results(status)
    assert result["running"] == [] and result["shares"]["s"]["manual"] and result["shares"]["s"]["removed"] == 2

    # The same request isn't repeated, not even after a restart.
    (bin_of(share.path) / "new").write_text("x")
    again = Recycler(users, status, state)
    again.next_timed = float("inf")
    again.poll(shares)
    wait_idle(again)
    assert bin_files(share) == ["new"]


def test_stale_unknown_or_blocked_requests_are_ignored(share, dirs):
    users, status, state = dirs
    recycler = Recycler(users, status, state)
    recycler.next_timed = float("inf")
    (users / recycle.REQUEST_FILE).write_text(json.dumps({
        "s": {"id": "1", "time": int(time.time()) - recycle.REQUEST_MAX_AGE - 1},
        "other": {"id": "2", "time": int(time.time())},
        "bad": "x",
    }))
    recycler.poll({"s": share})
    request_empty(users, "s")
    recycler.poll({"s": share}, blocked={"s"})
    wait_idle(recycler)
    assert len(bin_files(share)) == 4


def test_timed_cleanup_only_for_shares_with_days(share, dirs):
    users, status, state = dirs
    forever = Share("f", share.path, users={"a": "read"})
    off = Share("o", share.path, users={"a": "read"}, recycle=False, recycle_days=1)
    recycler = Recycler(users, status, state)
    queued = []
    recycler._queue = lambda s, everything: queued.append((s.name, everything))
    recycler.poll({"s": share, "f": forever, "o": off})
    recycler.poll({"s": share, "f": forever, "o": off})  # not due again yet
    assert queued == [("s", False)]


def test_timed_cleanup_remembers_first_seen(share, dirs):
    users, status, state = dirs
    recycler = Recycler(users, status, state)
    recycler.poll({"s": share})
    wait_idle(recycler)
    seen = json.loads(state.read_text())["seen"][share.path]
    assert set(seen) == {"a.txt", "docs/b.txt"}
    assert bin_files(share) == ["a.txt", "docs", "docs/b.txt"]  # only the empty folder went
    assert "s" not in read_results(status)["shares"]  # nothing removed, nothing to report


def test_read_results_without_file(tmp_path):
    assert read_results(tmp_path) == {}
