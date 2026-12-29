"""Which sessions with no tab are saved for the other PCs, and offered from them
(`carry_past.py`)."""

import os
import time
from dataclasses import replace
from pathlib import Path

import pytest
from two_pcs import DESK, SESSION, TwoPcs

from agent_terminal import carry_past
from agent_terminal.carry import Carrier, Known
from agent_terminal.carry_past import offered, past_folders, to_save

HOUR = 3600.0


@pytest.fixture
def pcs(tmp_path_factory) -> TwoPcs:
    return TwoPcs(tmp_path_factory.mktemp("p"))


def aged(path: Path, seconds: float) -> None:
    at = time.time() - seconds
    os.utime(path, (at, at))


def saved(pcs: TwoPcs) -> Known:
    known = Carrier(pcs.settings, pcs.store, DESK).save(pcs.tab(), None)
    assert known is not None
    return known


def test_the_folders_are_the_projects_and_each_tabs(pcs):
    elsewhere = pcs.base / "elsewhere"
    elsewhere.mkdir()
    tabs = [pcs.tab(project_path=str(elsewhere)), pcs.tab(project_path=str(pcs.base / "gone"))]
    found = past_folders(pcs.settings, [*tabs, pcs.tab()])
    assert found[0] == pcs.pc and found[-1] == elsewhere
    assert found.count(pcs.repo) == 1


def test_a_recent_session_no_tab_has_is_to_save_as_its_tab(pcs):
    aged(pcs.transcript(), HOUR)
    [tab] = to_save(pcs.settings, [], {})
    assert (tab.session_id, tab.project_path, tab.cwd) == (SESSION, str(pcs.repo), str(pcs.tree))
    assert tab.updated_at == tab.created_at == pytest.approx(time.time() - HOUR, abs=60)
    assert to_save(pcs.settings, [pcs.tab()], {}) == [], "a tab has it"


@pytest.mark.parametrize("age", [0.0, carry_past.PAST_SECONDS + HOUR])
def test_one_just_written_to_or_long_past_is_left(pcs, age):
    aged(pcs.transcript(), age)
    assert to_save(pcs.settings, [], {}) == []


def test_one_saved_already_is_left_until_it_gains_something(pcs):
    known = {SESSION: saved(pcs)}
    aged(pcs.transcript(), HOUR)
    assert to_save(pcs.settings, [], known) == []
    pcs.say("in a terminal of its own")
    aged(pcs.transcript(), HOUR)
    assert len(to_save(pcs.settings, [], known)) == 1


def test_one_too_long_is_left_and_logged(pcs, monkeypatch, caplog):
    caplog.set_level("INFO", logger="agent_terminal.carry_past")
    aged(pcs.transcript(), HOUR)
    monkeypatch.setattr(carry_past, "MAX_BYTES", 1)
    assert to_save(pcs.settings, [], {}) == []
    assert f"session {SESSION} is too long to save" in caplog.text


def test_a_group_is_offered_its_own_the_latest_first(pcs):
    entry = saved(pcs).entry
    main = replace(
        entry,
        session_id="main",
        work=None,
        tab={**entry.tab, "cwd": None, "title": None, "updated_at": 5.0},
    )
    other = replace(entry, tab={**entry.tab, "project_path": str(pcs.base)})
    found = offered([entry, other, main], pcs.repo)
    assert [(s.session_id, s.tree, s.last_active) for s, _ in found] == [
        ("main", pcs.repo, 5.0),
        (SESSION, pcs.tree, 1.0),
    ]
    assert [facts.branch for _, facts in found] == [None, "calm"]
    assert found[0][0].version == entry.version
    # A group opened on a worktree has its repository's sessions, as it has this PC's.
    assert len(offered([entry], pcs.tree)) == 1
