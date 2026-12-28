"""A session saved on one PC and taken up on another (`carry.py`)."""

import json
import shutil
from dataclasses import replace

import pytest
from two_pcs import DESK, LAPTOP, SESSION, TwoPcs, git

from agent_terminal import carry
from agent_terminal.carry import (
    AHEAD,
    BEHIND,
    DIVERGED,
    SAME,
    Carrier,
    CarryError,
    Entry,
    Known,
    Packing,
    can_carry,
    descended,
    entry_from_dict,
    index_text,
    parse_index,
    relation,
    short_name,
    tab_for,
)
from agent_terminal.carry_work import Diverged


@pytest.fixture
def pcs(tmp_path_factory) -> TwoPcs:
    return TwoPcs(tmp_path_factory.mktemp("p"))


def carrier(pcs: TwoPcs) -> Carrier:
    return Carrier(pcs.settings, pcs.store, pcs.at)


def saved(pcs: TwoPcs, known: Known | None = None, **fields) -> Known:
    found = carrier(pcs).save(pcs.tab(**fields), known)
    assert found is not None
    return found


def test_there_and_back_again(pcs):
    (pcs.tree / "draft.txt").write_text("draft\n")
    side = pcs.transcript().with_suffix("") / "subagents" / "a.jsonl"
    side.parent.mkdir(parents=True)
    side.write_text("sub\n")
    at_desk = saved(pcs)

    pcs.go_to(LAPTOP)
    taken, cut = carrier(pcs).take(at_desk.entry, None)
    assert cut
    assert "hello from the desk" in pcs.transcript().read_text()
    assert (pcs.tree / "draft.txt").read_text() == "draft\n"
    assert side.read_text() == "sub\n"
    pcs.say("hello from the cafe")
    (pcs.tree / "draft.txt").write_text("better draft\n")
    (pcs.tree / "cafe.txt").write_text("cafe\n")
    git(pcs.tree, "add", "cafe.txt")
    git(pcs.tree, "commit", "--message", "cafe")
    at_cafe = saved(pcs, taken)
    assert relation(at_desk.entry, at_cafe.entry) == AHEAD
    assert relation(at_cafe.entry, at_desk.entry) == BEHIND

    pcs.go_to(DESK)
    back, cut = carrier(pcs).take(at_cafe.entry, at_desk)
    assert not cut
    assert "hello from the cafe" in pcs.transcript().read_text()
    assert (pcs.tree / "draft.txt").read_text() == "better draft\n"
    assert git(pcs.tree, "log", "-1", "--format=%s") == "cafe"
    assert git(pcs.tree, "status", "--porcelain") == "?? draft.txt"
    assert saved(pcs, back).entry.version == at_cafe.entry.version, "nothing new since"


def test_a_session_that_gained_nothing_keeps_its_version(pcs):
    first = saved(pcs)
    again = saved(pcs, first, title="Renamed")
    assert again.entry.version == first.entry.version
    assert again.entry.tab["title"] == "Renamed"
    (pcs.tree / "by-hand.txt").write_text("edited\n")
    edited = saved(pcs, again)
    assert relation(first.entry, edited.entry) == AHEAD
    assert edited.entry.parts == first.entry.parts


def test_a_removed_worktree_is_no_change_and_keeps_its_work(pcs):
    (pcs.tree / "draft.txt").write_text("draft\n")
    first = saved(pcs)
    shutil.rmtree(pcs.tree)
    after = saved(pcs, first)
    assert after.entry.version == first.entry.version
    assert after.entry.work == first.entry.work
    carrier(pcs).take(after.entry, after)
    assert (pcs.tree / "draft.txt").read_text() == "draft\n"


def test_what_is_stored_is_not_packed_again(pcs, tmp_path):
    (pcs.tree / "draft.txt").write_text("draft\n")
    known = saved(pcs)
    packing = Packing(known, "blobs/m/s", tmp_path)
    assert packing.transcript(pcs.transcript()) == known.entry.parts
    assert packing.side(tmp_path / "none") is None
    assert packing.work(pcs.tree, SESSION) == (known.entry.work, known.entry.bundle)
    assert packing.uploads == {}
    (pcs.tree / "draft.txt").write_text("more\n")
    _, bundle = packing.work(pcs.tree, SESSION)
    assert list(packing.uploads) == [bundle]


def test_nothing_said_is_nothing_to_save(pcs):
    assert carrier(pcs).save(pcs.tab(session_id="unknown"), None) is None
    assert carrier(pcs).save(pcs.tab(session_id=None), None) is None
    pcs.transcript().write_text('{"half a line')
    assert carrier(pcs).save(pcs.tab(), None) is None


def test_a_main_checkouts_files_stay_and_are_counted(pcs):
    (pcs.repo / "loose.txt").write_text("loose\n")
    git(pcs.repo, "config", "status.showUntrackedFiles", "normal")
    (pcs.repo / ".git" / "info" / "exclude").write_text(".claude/\n")
    found = saved(pcs, worktree=False, cwd=str(pcs.repo)).entry
    assert (found.work, found.bundle, found.left_behind) == (None, None, 1)
    pcs.go_to(LAPTOP)
    _, cut = carrier(pcs).take(found, None)
    assert not cut and not (pcs.repo / "loose.txt").exists()


def test_a_conversation_that_went_on_here_is_not_replaced(pcs):
    first = saved(pcs)
    pcs.go_to(LAPTOP)
    taken, _ = carrier(pcs).take(first.entry, None)
    pcs.say("there")
    away = saved(pcs, taken)
    pcs.go_to(DESK)
    pcs.say("here")
    with pytest.raises(Diverged, match="gone on by itself"):
        carrier(pcs).take(away.entry, first)
    assert relation(saved(pcs, first).entry, away.entry) == DIVERGED
    assert "there" not in pcs.transcript().read_text()


def test_a_copy_is_a_session_and_a_worktree_of_its_own(pcs):
    (pcs.tree / "draft.txt").write_text("draft\n")
    entry = saved(pcs).entry
    pcs.go_to(LAPTOP)
    carrier(pcs).take(entry, None)
    (pcs.tree / "draft.txt").write_text("mine\n")
    tab = carrier(pcs).copy(entry)
    tree = pcs.tree.with_name("calm-otter-ml5")
    assert tab.session_id != SESSION and tab.cwd == str(tree) and tab.carried
    assert (tree / "draft.txt").read_text() == "draft\n"
    assert (pcs.tree / "draft.txt").read_text() == "mine\n"
    assert git(tree, "branch", "--show-current") == "calm-ml5"
    record = json.loads(pcs.transcript(tab.session_id, tree).read_text())
    assert (record["sessionId"], record["cwd"]) == (tab.session_id, str(tree))
    assert carrier(pcs).copy(entry).cwd == str(pcs.tree.with_name("calm-otter-ml5-2"))


def test_a_copy_of_a_main_checkouts_session_is_the_conversation_alone(pcs):
    entry = saved(pcs, worktree=False, cwd=str(pcs.repo)).entry
    tab = carrier(pcs).copy(entry)
    assert tab.cwd == str(pcs.repo) and not tab.carried
    assert pcs.transcript(tab.session_id).exists()


def test_a_project_not_on_this_pc_is_said(pcs):
    entry = saved(pcs).entry
    missing = replace(entry, tab={**entry.tab, "project_path": str(pcs.pc / "absent")})
    with pytest.raises(CarryError, match="clone it first"):
        carrier(pcs).take(missing, None)
    plain = pcs.pc / "plain"
    plain.mkdir()
    with pytest.raises(CarryError, match="not a git repository"):
        carrier(pcs).take(replace(entry, tab={**entry.tab, "project_path": str(plain)}), None)


def test_a_main_checkout_is_never_replaced(pcs):
    entry = saved(pcs).entry
    with pytest.raises(CarryError, match="not a worktree"):
        carrier(pcs).take(replace(entry, tab={**entry.tab, "cwd": str(pcs.repo)}), None)


def test_a_damaged_store_is_said(pcs):
    entry = saved(pcs).entry
    (pcs.base / "store" / entry.parts[0].blob).write_bytes(b"not gzip")
    pcs.go_to(LAPTOP)
    with pytest.raises(CarryError, match="could not rebuild"):
        carrier(pcs).take(entry, None)
    assert not pcs.transcript().exists()


def test_an_index_reads_back_as_written(pcs):
    entry: Entry = replace(saved(pcs).entry, closed=True, left_behind=2)
    entries, working = parse_index(index_text(DESK, [entry], [SESSION]).encode())
    assert entries == [entry] and working == {SESSION}
    assert entry.blobs() == {entry.parts[0].blob}
    with pytest.raises(ValueError, match="another version"):
        parse_index(b'{"schema": 99}')


@pytest.mark.parametrize(
    "change",
    [
        {"session_id": "../x"},
        {"slug": "a/b"},
        {"version": None},
        {"parts": []},
        {"parts": [{"blob": "blobs/../../x", "end": 1, "sha": "a"}]},
        {"side": "elsewhere/x"},
        {"work": {"branch": "--force", "head": "a" * 40, "commit": "a" * 40}},
        {"work": {"branch": "b", "head": "--x", "commit": "a" * 40}},
        {"tab": None},
    ],
)
def test_a_malformed_entry_is_refused(pcs, change):
    data = json.loads(json.dumps(saved(pcs).entry.to_dict()))
    assert entry_from_dict(data).session_id == SESSION
    with pytest.raises(ValueError):
        entry_from_dict({**data, **change})


def test_settling_two_sides_puts_both_behind(pcs):
    mine = saved(pcs).entry
    theirs = replace(mine, version="theirs")
    assert relation(mine, mine) == SAME
    assert relation(mine, theirs) == DIVERGED
    settled = replace(mine, version="settled", ancestry=descended(mine, theirs))
    assert relation(mine, settled) == relation(theirs, settled) == AHEAD


def test_ancestry_keeps_the_latest(monkeypatch, pcs):
    monkeypatch.setattr(carry, "MAX_ANCESTRY", 2)
    entry = replace(saved(pcs).entry, version="c", ancestry=("a", "b"))
    assert descended(entry) == ("b", "c")


def test_which_tabs_can_be_carried(pcs):
    assert can_carry(pcs.tab())
    assert can_carry(pcs.tab(agent="local", local_client="claude"))
    assert not can_carry(pcs.tab(agent="codex"))
    assert not can_carry(pcs.tab(session_id=None))


def test_a_tab_for_a_session_is_new_here(pcs):
    tab = tab_for(saved(pcs).entry)
    assert tab.id != "t" and tab.session_id == SESSION and tab.title == "Otters"


def test_a_pc_is_named_as_its_user_would():
    assert short_name("DESKTOP-ML5F3PJ") == "ML5F3PJ"
    assert short_name("alex-pc") == "alex-pc"
