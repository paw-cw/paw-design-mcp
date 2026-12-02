# -*- coding: utf-8 -*-
import pytest

from paw_mcp.history import BookHistory, history_key
from paw_mcp.paw_workbook import PawError


def test_history_key():
    assert history_key("_ABC123") == "_ABC123"
    assert history_key(r"C:\books\4. COGS.txt").startswith("file-4._COGS")


def test_commit_log_and_load(tmp_path):
    h = BookHistory(folder=str(tmp_path / "hist"), remote="", auto_publish=False)
    v1 = h.commit("book1", {"name": "a"}, "pulled", meta={"book": "book1"})
    assert h.commit("book1", {"name": "a"}, "no change") is None
    v2 = h.commit("book1", {"name": "b"}, "renamed")
    log = h.log("book1")
    assert [r["version"] for r in log] == [v2, v1]
    assert log[0]["message"] == "renamed"
    assert h.load("book1", v1) == {"name": "a"}


def test_unchanged_book_adds_no_version_unless_always(tmp_path):
    h = BookHistory(folder=str(tmp_path / "hist"), remote="", auto_publish=False)
    h.commit("b", {"x": 1}, "pulled 'b' from PAW", meta={"asset": {"id": "b"}})
    assert h.commit("b", {"x": 1}, "tool that changed nothing", meta={"last_action": "x"}) is None
    v = h.commit("b", {"x": 1}, "pushed to copy", meta={"last_action": "push"}, always=True)
    assert v and h.log("b")[0]["message"] == "pushed to copy"
    assert h.meta("b")["last_action"] == "push"
    assert h.latest_pull("b") == h.log("b")[-1]["version"]


def test_load_rejects_non_commit_ids(tmp_path):
    h = BookHistory(folder=str(tmp_path / "hist"), remote="", auto_publish=False)
    with pytest.raises(PawError):
        h.load("book1", "HEAD; rm -rf")


def test_publish_needs_a_remote(tmp_path):
    h = BookHistory(folder=str(tmp_path / "hist"), remote="", auto_publish=False)
    with pytest.raises(PawError, match="PAW_BOOK_HISTORY_REMOTE"):
        h.publish()
