import json
import logging

from agent_terminal.local_sessions import kind_of, load, record, record_tabs
from agent_terminal.store import Tab


def test_a_recorded_session_is_known_with_its_tool(tmp_path):
    path = tmp_path / "data" / "local-sessions.json"
    record(path, "s-1", "claude")
    record(path, "s-2", "claude")
    assert load(path) == {"s-1": "claude", "s-2": "claude"}
    assert not path.with_suffix(".tmp").exists()


def test_recording_one_again_changes_nothing(tmp_path):
    path = tmp_path / "local-sessions.json"
    record(path, "s-1", "claude")
    stamp = path.stat().st_mtime_ns
    record(path, "s-1", "claude")
    assert path.stat().st_mtime_ns == stamp


def test_no_file_is_no_local_sessions(tmp_path):
    assert load(tmp_path / "absent.json") == {}


def test_an_unreadable_file_is_none_and_said(tmp_path, caplog):
    path = tmp_path / "local-sessions.json"
    path.write_text("{not json", encoding="utf-8")
    caplog.set_level(logging.ERROR, logger="agent_terminal.local_sessions")
    assert load(path) == {}
    assert "could not read" in caplog.text


def test_odd_entries_are_dropped(tmp_path):
    path = tmp_path / "local-sessions.json"
    path.write_text(json.dumps({"s-1": "claude", "s-2": 3}), encoding="utf-8")
    assert load(path) == {"s-1": "claude"}
    path.write_text("[1, 2]", encoding="utf-8")
    assert load(path) == {}


def tab(tab_id: str, agent: str, session_id: str | None, client: str | None) -> Tab:
    return Tab(
        id=tab_id,
        project="p",
        project_path="/p",
        agent=agent,
        created_at=0.0,
        session_id=session_id,
        local_client=client,
    )


def test_only_local_tabs_with_a_session_are_written_down(tmp_path):
    path = tmp_path / "local-sessions.json"
    record_tabs(
        path,
        [
            tab("a", "local", "s-local", "claude"),
            tab("b", "local", "s-older", None),
            tab("c", "local", None, "opencode"),
            tab("d", "claude", "s-plain", None),
        ],
    )
    # A tab saved before the choice of tool ran Claude Code.
    assert load(path) == {"s-local": "claude", "s-older": "claude"}


def test_a_session_reopens_as_whoever_began_it():
    known = {"local-one": "claude"}
    assert kind_of(known, "local-one") == ("local", "claude")
    # Anything not written down began as a plain Claude session, and stays one.
    assert kind_of(known, "plain-one") == ("claude", None)
