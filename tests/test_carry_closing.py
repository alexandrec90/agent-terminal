"""What the PCs ask each other to close (`carry_closing.py`). `test_carry_sync.py` has the
two PCs doing it."""

import json

import pytest

from agent_terminal.carry import Entry, index_text, parse_closing
from agent_terminal.carry_closing import Closing


def entry(version: str, session_id: str = "s", closed: bool = False) -> Entry:
    return Entry(session_id, version, (), "PC", 1.0, {}, "slug", (), closed=closed)


def test_an_ask_outlives_the_app_until_nobody_has_the_tab_open(tmp_path):
    file = tmp_path / "closing.json"
    Closing(file).ask([entry("v"), entry("old", closed=True)])
    closing = Closing(file)
    assert closing.asked == {"v"}, "only an open tab can be closed"
    closing.update([entry("v")], set(), set())
    assert Closing(file).asked == {"v"}
    closing.update([entry("v", closed=True)], set(), set())
    assert Closing(file).asked == set()


@pytest.mark.parametrize(("version", "here"), [("newer", set()), ("v", {"s"})])
def test_an_ask_ends_when_the_session_goes_on_or_opens_here(tmp_path, version, here):
    closing = Closing(tmp_path / "closing.json")
    closing.ask([entry("v")])
    closing.update([entry(version)], here, set())
    assert closing.asked == set()


def test_a_request_is_obeyed_once_for_as_long_as_it_stands(tmp_path):
    file = tmp_path / "closing.json"
    closing = Closing(file)
    assert not closing.wanted("v")
    closing.update([], set(), {"v"})
    assert closing.wanted("v")
    closing.obeyed("v")
    again = Closing(file)
    again.update([], set(), {"v"})
    assert not again.wanted("v"), "nor after a restart"
    again.update([], set(), set())
    again.update([], set(), {"v"})
    assert again.wanted("v"), "asked anew"


@pytest.mark.parametrize("text", ["[", "[]", "{}"])
def test_a_bad_file_is_as_none(tmp_path, text, caplog):
    file = tmp_path / "closing.json"
    file.write_text(text, encoding="utf-8")
    assert Closing(file).asked == set()
    assert "could not read" in caplog.text


def test_an_index_says_what_to_close_and_an_older_ones_nothing():
    assert parse_closing(index_text("PC", [], [], {"b", "a"}).encode()) == {"a", "b"}
    assert parse_closing(b'{"schema": 1, "entries": []}') == set()
    assert parse_closing(json.dumps({"closing": "all"}).encode()) == set()
    assert parse_closing(json.dumps({"closing": ["a", 1]}).encode()) == {"a"}
