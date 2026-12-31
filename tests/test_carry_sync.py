"""The user's PCs kept in step (`carry_sync.py`, `carry_shelf.py`, `carry_rounds.py`): what
each lists, saves and takes up."""

import asyncio
import json
import os
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from two_pcs import DESK, LAPTOP, SESSION, TwoPcs

from agent_terminal import carry_rounds, carry_shelf
from agent_terminal.attention import BLOCKED, IDLE, WORKING
from agent_terminal.carry import is_paused, tab_for
from agent_terminal.carry_rounds import CarryLinks, Rounds, look
from agent_terminal.carry_shelf import Shelf, heads, load_known, save_known
from agent_terminal.carry_store import StoreError
from agent_terminal.carry_sync import OPENED_LINE, CarrySync, log_shown
from agent_terminal.gitinfo import GitError
from agent_terminal.settings import Settings
from agent_terminal.store import Tab

LONG_AGO = float("-inf")


class Pc:
    """One PC's `CarrySync`, with the manager's part played by lists."""

    def __init__(self, pcs: TwoPcs, machine: str, tabs: list[Tab], store: Any = None) -> None:
        self.tabs = tabs
        self.live: dict[str, Any] = {}
        self.messages: list[dict[str, Any]] = []
        self.restarted: list[Any] = []
        self.saves = 0
        self.active_id: str | None = None
        self.moves = 0
        self.show(*tabs)
        links = CarryLinks(
            tabs=lambda: self.tabs,
            live=lambda: self.live,
            active_id=lambda: self.active_id,
            redraw=lambda: None,
            saved=self.note_save,
            emit=self.messages.append,
            moves=lambda: self.moves,
            open=self.open,
            restart=self.restart,
            close=self.close,
        )
        self.sync = CarrySync(pcs.settings, links, store or pcs.store, machine)
        self.shelf: Shelf = self.sync.shelf
        self.rounds: Rounds = self.sync.rounds

    def show(self, *tabs: Tab) -> None:
        for tab in tabs:
            self.live[tab.id] = SimpleNamespace(tab=tab, status=IDLE)

    def close_all(self) -> None:
        self.tabs.clear()
        self.live.clear()

    def note_save(self) -> None:
        self.saves += 1

    async def open(self, tab: Tab, show: bool) -> None:
        self.tabs.append(tab)
        self.show(tab)
        if show:
            self.active_id = tab.id

    async def close(self, tab: Tab) -> None:
        self.tabs.remove(tab)
        del self.live[tab.id]

    async def restart(self, live: Any) -> None:
        self.restarted.append(live)
        await self.sync.before_start(live.tab)

    async def round(self) -> None:
        """Two looks, as a transcript must hold still between them, with the others read."""
        for _ in range(2):
            self.shelf.read_at = LONG_AGO
            await self.rounds.tick()

    async def ask(self, kind: str, **fields: Any) -> None:
        await self.sync.handlers()[kind]({"type": kind, **fields})

    def carried(self, tab: Tab) -> Any:
        return self.sync.tab_fields(tab)["carry"]

    def last(self) -> dict[str, Any]:
        return next(m for m in reversed(self.messages) if m["type"] == "carry")

    def said(self, text: str) -> bool:
        return any(text in m.get("data", "") for m in self.messages)


@pytest.fixture
def run(tmp_path_factory) -> Callable[[Callable[[TwoPcs], Awaitable[None]]], None]:
    pcs = TwoPcs(tmp_path_factory.mktemp("p"))

    def go(body: Callable[[TwoPcs], Awaitable[None]]) -> None:
        async def main() -> None:
            await body(pcs)

        asyncio.run(main())

    return go


async def carried_away(pcs: TwoPcs) -> tuple[Pc, Pc]:
    """The desk's session opened on the laptop and gone on with there, and saved."""
    desk = Pc(pcs, DESK, [pcs.tab()])
    await desk.round()
    pcs.go_to(LAPTOP)
    laptop = Pc(pcs, LAPTOP, [])
    await laptop.round()
    [row] = laptop.sync.rows()
    await laptop.ask("carry_open", session_id=row["session_id"], version=row["version"])
    pcs.say("from the cafe")
    (pcs.tree / "cafe.txt").write_text("cafe\n")
    await laptop.round()
    return desk, laptop


def test_the_other_pcs_tab_is_listed_and_opens_here(run):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        assert desk.sync.rows() == [], "its own are not another PC's"
        pcs.go_to(LAPTOP)
        laptop = Pc(pcs, LAPTOP, [])
        await laptop.round()
        [row] = laptop.last()["sessions"]
        assert (row["title"], row["project"], row["machine"]) == ("Otters", "repo", "ML5")
        assert row["here"] and not row["working"] and not row["opening"]
        await laptop.ask("carry_open", session_id=SESSION, version=row["version"])
        [tab] = laptop.tabs
        assert tab.session_id == SESSION and tab.carried and pcs.tree.is_dir()
        assert laptop.last()["sessions"] == [], "open here now"

    run(body)


@pytest.mark.parametrize(
    ("moves", "asked_again", "shown"), [(0, False, True), (1, False, False), (1, True, True)]
)
def test_a_session_slow_to_come_is_gone_to_only_if_the_user_stayed(
    run, caplog, monkeypatch, moves, asked_again, shown
):
    async def body(pcs: TwoPcs) -> None:
        caplog.set_level("INFO", logger="agent_terminal.carry_sync")
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        pcs.go_to(LAPTOP)
        laptop = Pc(pcs, LAPTOP, [])
        await laptop.round()
        [row] = laptop.sync.rows()
        laptop.active_id = "mine"
        ask = {"session_id": SESSION, "version": row["version"]}
        fetch = laptop.sync._take_or_copy

        async def slow(entry: Any) -> Tab:
            laptop.moves += moves
            if asked_again:
                await laptop.ask("carry_open", **ask)
            return await fetch(entry)

        monkeypatch.setattr(laptop.sync, "_take_or_copy", slow)
        await laptop.ask("carry_open", **ask)
        [tab] = laptop.tabs
        assert tab.session_id == SESSION, "opened either way"
        assert laptop.active_id == (tab.id if shown else "mine")
        assert OPENED_LINE % (not shown, False) in caplog.messages

    run(body)


def test_coming_back_takes_up_what_was_done_away(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await carried_away(pcs)
        assert laptop.carried(laptop.tabs[0]) is None
        pcs.go_to(DESK)
        await desk.round()
        tab = desk.tabs[0]
        assert desk.carried(tab) == {"state": "ahead", "machine": "alex-pc"}
        await desk.ask("carry_take", id=tab.id)
        assert desk.restarted and desk.saves == 1
        assert "from the cafe" in pcs.transcript().read_text()
        assert (pcs.tree / "cafe.txt").exists()
        assert desk.carried(tab) is None
        assert desk.said("Picking up what alex-pc did")

    run(body)


def test_a_tab_that_starts_asks_first_though_the_app_was_closed(run):
    async def body(pcs: TwoPcs) -> None:
        await carried_away(pcs)
        pcs.go_to(DESK)
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.sync.before_start(desk.tabs[0])
        assert "from the cafe" in pcs.transcript().read_text()

    run(body)


def test_a_session_gone_on_in_both_opens_as_a_second_tab(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await carried_away(pcs)
        pcs.go_to(DESK)
        pcs.say("from the desk again")
        await desk.round()
        tab = desk.tabs[0]
        assert desk.carried(tab)["state"] == "diverged"
        await desk.sync.before_start(tab)
        assert "from the cafe" not in pcs.transcript().read_text(), "nothing is overwritten"
        await desk.ask("carry_copy", id=tab.id)
        copied = desk.tabs[1]
        assert copied.cwd == str(pcs.tree.with_name("calm-otter-alex-pc"))
        there = pcs.transcript(str(copied.session_id), Path(copied.cwd))
        assert "from the cafe" in there.read_text()
        assert desk.carried(tab) is None, "settled"
        await desk.round()
        pcs.go_to(LAPTOP)
        await laptop.round()
        assert laptop.carried(laptop.tabs[0])["state"] == "ahead"
        await laptop.ask("carry_copy", id="gone")

    run(body)


def test_opening_one_this_pc_changed_after_closing_it_makes_a_copy(run):
    async def body(pcs: TwoPcs) -> None:
        desk, _ = await carried_away(pcs)
        pcs.go_to(DESK)
        desk.close_all()
        pcs.say("said here, and never saved")
        await desk.round()
        [row] = desk.sync.rows()
        await desk.ask("carry_open", session_id=SESSION, version=row["version"])
        assert desk.tabs[0].session_id != SESSION
        assert "never saved" in pcs.transcript().read_text()

    run(body)


def test_a_tab_closed_away_still_tells_the_pc_that_is_behind(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await carried_away(pcs)
        laptop.close_all()
        await laptop.round()
        [entry] = laptop.shelf.own_entries()
        assert entry.closed
        pcs.go_to(DESK)
        await desk.round()
        await desk.ask("carry_take", id="t")
        await desk.round()
        assert "from the cafe" in pcs.transcript().read_text()
        pcs.go_to(LAPTOP)
        await laptop.round()
        [entry] = laptop.shelf.own_entries()
        assert entry.closed, "still there to resume, once the desk closes it too"
        assert laptop.sync.rows() == [], "closed here, and the desk did nothing more"
        await laptop.ask("carry_open", session_id=SESSION, version=entry.version)
        assert laptop.tabs[0].session_id == SESSION

    run(body)


def test_a_tab_taken_up_and_closed_here_stays_closed_until_the_other_pc_goes_on(run, caplog):
    async def body(pcs: TwoPcs) -> None:
        caplog.set_level("INFO", logger="agent_terminal.carry_shelf")
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        pcs.go_to(LAPTOP)
        laptop = Pc(pcs, LAPTOP, [])
        await laptop.round()
        [row] = laptop.sync.rows()
        await laptop.ask("carry_open", session_id=SESSION, version=row["version"])
        assert "not listed" not in caplog.text, "on its way here is not closed here"
        laptop.close_all()
        await laptop.round()
        assert laptop.sync.rows() == [], "still open on the desk, but closed here"
        assert caplog.messages.count(carry_shelf.LEFT_OUT_LINE % SESSION) == 1
        [(session, _)] = laptop.shelf.past(pcs.repo)
        assert session.session_id == SESSION, "still there to resume"
        pcs.go_to(DESK)
        pcs.say("more from the desk")
        await desk.round()
        pcs.go_to(LAPTOP)
        await laptop.round()
        [row] = laptop.sync.rows()
        assert row["session_id"] == SESSION, "the desk went on with it"

    run(body)


async def closed_from_the_laptop(pcs: TwoPcs) -> tuple[Pc, Pc]:
    """The desk's tab, closed from the laptop without being opened there."""
    desk = Pc(pcs, DESK, [pcs.tab()])
    await desk.round()
    pcs.go_to(LAPTOP)
    laptop = Pc(pcs, LAPTOP, [])
    await laptop.round()
    assert len(laptop.sync.rows()) == 1
    await laptop.ask("carry_close", session_id=SESSION)
    assert laptop.last()["sessions"] == [], "gone here at once"
    assert len(laptop.shelf.past(pcs.repo)) == 1, "still there to resume"
    assert laptop.tabs == []
    await laptop.round()
    return desk, laptop


def test_a_tab_closed_from_another_pc_closes_once_and_can_be_opened_again(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await closed_from_the_laptop(pcs)
        pcs.go_to(DESK)
        await desk.round()
        assert desk.tabs == []
        await desk.open(pcs.tab(), True)
        again = Pc(pcs, DESK, desk.tabs)
        await again.round()
        await again.round()
        assert len(again.tabs) == 1, "opened again since, though the ask still stands"
        again.close_all()
        await again.round()
        pcs.go_to(LAPTOP)
        await laptop.round()
        assert laptop.shelf.closing.asked == set(), "seen to be closed"
        assert laptop.sync.rows() == []

    run(body)


def test_a_tab_gone_on_with_since_is_not_closed_from_another_pc(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await closed_from_the_laptop(pcs)
        pcs.go_to(DESK)
        desk.live["t"].status = WORKING
        await desk.round()
        assert len(desk.tabs) == 1, "never under its agent"
        pcs.say("one more thing")
        desk.live["t"].status = IDLE
        await desk.round()
        assert len(desk.tabs) == 1
        pcs.go_to(LAPTOP)
        await laptop.round()
        assert len(laptop.sync.rows()) == 1, "it went on, so it is listed again"

    run(body)


def test_a_session_closed_there_is_offered_by_its_group_here_and_opens(run):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        desk.close_all()
        await desk.round()
        assert desk.shelf.past(pcs.repo) == [], "its own are on its disk"
        pcs.go_to(LAPTOP)
        laptop = Pc(pcs, LAPTOP, [])
        await laptop.round()
        assert laptop.sync.rows() == [], "open nowhere"
        assert laptop.shelf.past(pcs.base) == [], "another folder's group"
        [(session, facts)] = laptop.shelf.past(pcs.repo)
        assert (session.session_id, session.title, session.machine) == (SESSION, "Otters", "ML5")
        assert (session.tree, facts.repository, facts.branch) == (pcs.tree, pcs.repo, "calm")
        await laptop.ask("carry_open", session_id=SESSION, version=session.version)
        assert laptop.tabs[0].session_id == SESSION and pcs.tree.is_dir()
        assert any(m.get("opening") == ["Opening Otters from ML5…"] for m in laptop.messages)
        assert laptop.last()["opening"] == []
        assert laptop.shelf.past(pcs.repo) == [], "open here now"

    run(body)


def test_a_session_no_tab_ever_had_is_saved_for_the_others(run):
    async def body(pcs: TwoPcs) -> None:
        an_hour_ago = time.time() - 3600
        os.utime(pcs.transcript(), (an_hour_ago, an_hour_ago))
        desk = Pc(pcs, DESK, [])
        await desk.round()
        assert desk.shelf.own_entries() == [], "not as the app starts"
        desk.rounds.past_at = LONG_AGO
        await desk.round()
        [entry] = desk.shelf.own_entries()
        assert entry.closed and entry.tab["updated_at"] == pytest.approx(an_hour_ago)
        desk.rounds.past_at = LONG_AGO
        await desk.round()
        assert desk.shelf.own_entries() == [entry], "saved once"

    run(body)


def test_a_side_closed_there_calls_for_nothing_here(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await carried_away(pcs)
        laptop.close_all()
        await laptop.round()
        pcs.go_to(DESK)
        pcs.say("from the desk again")
        await desk.round()
        assert desk.carried(desk.tabs[0]) is None

    run(body)


def test_a_tab_closed_just_before_the_app_is_not_left_listed_as_open(run, monkeypatch, caplog):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.shelf.finish()
        assert pcs.store.indexes() == {}, "it never read the others, so it has no say"
        await desk.round()
        desk.close_all()
        await desk.shelf.finish()
        [entry] = json.loads(pcs.store.indexes()[DESK])["entries"]
        assert entry["closed"]

        async def never(_working: object) -> bool:
            return await asyncio.Event().wait()

        monkeypatch.setattr(carry_shelf, "FINISH_SECONDS", 0)
        monkeypatch.setattr(desk.shelf, "publish", never)
        await desk.shelf.finish()
        assert "before the other PCs could be told" in caplog.text

    run(body)


def test_what_the_page_shows_of_the_other_pcs_is_logged(run, caplog):
    async def body(pcs: TwoPcs) -> None:
        caplog.set_level("INFO", logger="agent_terminal.carry_sync")
        assert Pc(pcs, DESK, []).sync.handlers()["carry_shown"] is log_shown
        await log_shown({"type": "carry_shown", "sessions": 17, "grouped": 17})
        assert "other PCs' sessions shown: 17, under their projects: 17" in caplog.messages

    run(body)


def test_an_agent_mid_turn_is_not_saved_but_is_said_to_work(run):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        desk.live["t"].status = WORKING
        pcs.say("half a turn")
        await desk.round()
        index = json.loads(pcs.store.indexes()[DESK])
        assert index["working"] == [SESSION]
        assert len(index["entries"][0]["parts"]) == 1
        await desk.ask("carry_take", id="t")
        assert desk.restarted == [], "never ended under its agent"
        await desk.ask("carry_take", id="gone")
        pcs.go_to(LAPTOP)
        laptop = Pc(pcs, LAPTOP, [])
        await laptop.round()
        assert laptop.sync.rows()[0]["working"]

    run(body)


async def paused_at_the_desk(pcs: TwoPcs) -> tuple[Pc, Pc]:
    """The desk's app closed on a working agent, and the laptop then opened."""
    desk = Pc(pcs, DESK, [pcs.tab()])
    await desk.round()
    pcs.say("half a turn")
    desk.tabs[0].mid_turn = True
    desk.live.clear()
    await desk.rounds.finish(paused=True)
    pcs.go_to(LAPTOP)
    laptop = Pc(pcs, LAPTOP, [])
    await laptop.round()
    return desk, laptop


def test_a_turn_paused_as_the_app_closed_carries_on_at_another_pc(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await paused_at_the_desk(pcs)
        [row] = laptop.sync.rows()
        assert row["paused"] and not row["working"]
        await laptop.ask("carry_open", session_id=SESSION, version=row["version"])
        [tab] = laptop.tabs
        assert "half a turn" in pcs.transcript().read_text()
        await laptop.sync.before_start(tab)
        assert tab.mid_turn, "its start carries on with it"
        laptop.live[tab.id].status = WORKING
        await laptop.round()

        pcs.go_to(DESK)
        again = Pc(pcs, DESK, desk.tabs)
        await again.sync.before_start(again.tabs[0])
        assert not again.tabs[0].mid_turn, "the laptop is at work on it"

        pcs.go_to(LAPTOP)
        pcs.say("the rest of it")
        tab.mid_turn = False
        laptop.live[tab.id].status = IDLE
        await laptop.round()
        pcs.go_to(DESK)
        desk.tabs[0].mid_turn = True
        again = Pc(pcs, DESK, desk.tabs)
        await again.sync.before_start(again.tabs[0])
        assert "the rest of it" in pcs.transcript().read_text()
        assert not again.tabs[0].mid_turn, "the laptop finished it"

    run(body)


def test_a_turn_paused_again_away_carries_on_back_here(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await paused_at_the_desk(pcs)
        [row] = laptop.sync.rows()
        await laptop.ask("carry_open", session_id=SESSION, version=row["version"])
        pcs.say("more of it")
        await laptop.rounds.finish(paused=True)
        pcs.go_to(DESK)
        again = Pc(pcs, DESK, desk.tabs)
        await again.sync.before_start(again.tabs[0])
        assert "more of it" in pcs.transcript().read_text()
        assert again.tabs[0].mid_turn

    run(body)


def test_a_tab_stopped_on_a_question_is_not_paused_while_its_app_runs(run):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab(mid_turn=True)])
        desk.live["t"].status = BLOCKED
        await desk.round()
        [entry] = desk.shelf.own_entries()
        assert not is_paused(entry) and desk.tabs[0].mid_turn
        paused = replace(entry, tab={**entry.tab, "mid_turn": True})
        assert is_paused(paused) and tab_for(paused).mid_turn
        assert not tab_for(replace(paused, closed=True)).mid_turn, "the user was done with it"

    run(body)


def test_a_close_that_pauses_nothing_or_cannot_send_in_time_still_ends(run, monkeypatch, caplog):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab(mid_turn=True)])
        saves = []

        async def never() -> None:
            saves.append(1)
            await asyncio.Event().wait()

        monkeypatch.setattr(carry_rounds, "PAUSE_SECONDS", 0.01)
        monkeypatch.setattr(desk.rounds, "save_paused", never)
        await desk.rounds.finish(paused=True)
        assert saves == [], "it never read the others: there may be no store"
        await desk.shelf.read()
        await desk.rounds.finish(paused=False)
        assert saves == [], "a restart keeps its agents at work"
        await desk.rounds.finish(paused=True)
        assert saves and "before every paused turn was left" in caplog.text

    run(body)


def test_paused_turns_stop_at_a_store_that_cannot_be_reached(run):
    async def body(pcs: TwoPcs) -> None:
        tabs = [pcs.tab(mid_turn=True), pcs.tab("u", mid_turn=True)]
        store = SwitchedStore(pcs.store)
        desk = Pc(pcs, DESK, tabs, store=store)
        store.on = True
        await desk.shelf.read()
        store.on = False
        await desk.rounds.finish(paused=True)
        assert desk.shelf.problem and desk.shelf.known == {}

    run(body)


class SwitchedStore:
    """The PC that keeps sessions, off until `on`."""

    def __init__(self, store: Any) -> None:
        self.on = False
        self._store = store

    def __getattr__(self, name: str) -> Any:
        def refuse(*_args: Any) -> None:
            raise StoreError("always-on: Connection timed out")

        return getattr(self._store, name) if self.on else refuse


def test_a_pc_that_is_off_is_said_waited_for_and_caught_up_with(run):
    async def body(pcs: TwoPcs) -> None:
        store = SwitchedStore(pcs.store)
        desk = Pc(pcs, DESK, [pcs.tab()], store=store)
        await desk.round()
        assert desk.last()["problem"] == "always-on: Connection timed out"
        await desk.sync.before_start(desk.tabs[0])
        store.on = True
        await desk.rounds.tick()
        assert pcs.store.indexes() == {}, "not asked again at once"
        desk.shelf.tried_at = LONG_AGO
        await desk.round()
        assert desk.last()["problem"] == ""
        assert DESK in pcs.store.indexes()

    run(body)


def test_a_session_that_cannot_open_says_why(run):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        [entry] = desk.shelf.own_entries()
        pcs.store.delete([entry.parts[0].blob])
        pcs.go_to(LAPTOP)
        laptop = Pc(pcs, LAPTOP, [])
        await laptop.round()
        await laptop.ask("carry_open", session_id=SESSION, version="unknown")
        await laptop.ask("carry_open", session_id=SESSION, version=entry.version)
        assert laptop.tabs == []
        assert laptop.last()["error"].startswith("Could not open Otters: ")

    run(body)


def test_a_start_that_cannot_take_up_says_so_and_goes_on(run):
    async def body(pcs: TwoPcs) -> None:
        desk, laptop = await carried_away(pcs)
        pcs.store.delete([laptop.shelf.own_entries()[0].parts[-1].blob])
        pcs.go_to(DESK)
        await desk.round()
        await desk.sync.before_start(desk.tabs[0])
        assert desk.said("Could not pick up what alex-pc did")
        assert desk.carried(desk.tabs[0])["state"] == "ahead"

    run(body)


def test_a_session_git_refuses_does_not_hold_up_the_others(run, caplog, monkeypatch):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])

        def refuse(*_args: Any) -> None:
            raise GitError("index.lock exists")

        monkeypatch.setattr(desk.sync.carrier, "save", refuse)
        await desk.round()
        assert "index.lock exists" in caplog.text
        assert desk.shelf.problem == ""

    run(body)


def test_the_sweep_removes_only_what_nothing_names_twice_over(run):
    async def body(pcs: TwoPcs) -> None:
        desk, _ = await carried_away(pcs)
        pcs.go_to(DESK)
        source = pcs.base / "x"
        source.write_text("x")
        stray = f"blobs/{DESK}/{SESSION}/stray.gz"
        pcs.store.put({stray: source})
        desk.shelf.known.clear()
        desk.shelf.sweep()
        assert stray in pcs.store.blobs(DESK)
        desk.shelf.sweep()
        left = pcs.store.blobs(DESK)
        assert stray not in left and left, "the laptop's index still names the desk's part"
        pcs.store.put({"machines/future.json": source, stray: source})
        desk.shelf.sweep()
        desk.shelf.sweep()
        assert stray in pcs.store.blobs(DESK), "an index it cannot read may name anything"
        await desk.shelf.read()
        assert desk.shelf.others["future"] == []

    run(body)


def test_with_no_place_to_keep_sessions_nothing_happens(tmp_path):
    settings = Settings(data_dir=tmp_path, claude_home=tmp_path)
    pcs = SimpleNamespace(settings=settings, store=None)

    async def body() -> None:
        tab = Tab(
            id="t", project="p", project_path="p", agent="claude", created_at=1.0, session_id="s"
        )
        pc = Pc(pcs, DESK, [tab])
        await pc.ask("carry")
        assert pc.last()["on"] is False
        await pc.sync.before_start(tab)
        pc.sync.stop()
        assert list(tmp_path.iterdir()) == []

    asyncio.run(body())


def test_the_rounds_begin_once_asked_and_outlive_one_the_machine_refused(run, monkeypatch):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [])
        count = []
        twice = asyncio.Event()

        async def tick() -> None:
            count.append(1)
            if len(count) == 2:
                twice.set()
            raise OSError("disk")

        monkeypatch.setattr(carry_rounds, "TICK_SECONDS", 0)
        monkeypatch.setattr(desk.rounds, "tick", tick)
        await desk.ask("carry")
        await desk.ask("carry")
        await asyncio.wait_for(twice.wait(), 10)
        desk.sync.stop()

    run(body)


def test_known_sessions_survive_a_restart_and_a_bad_file(run):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        file = pcs.settings.carry_file
        assert load_known(file) == desk.shelf.known != {}
        save_known(file, {})
        assert load_known(file) == {}
        file.write_text("[")
        assert load_known(file) == {}
        assert load_known(pcs.base / "none") == {}

    run(body)


def test_a_session_long_closed_is_forgotten(run):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        known = desk.shelf.known[SESSION]
        old = replace(known, entry=replace(known.entry, session_id="old", saved_at=1.0))
        desk.shelf.keep("old", old)
        assert "old" in desk.shelf.known, "just noted"
        desk.shelf.keep(SESSION, known)
        assert set(desk.shelf.known) == {SESSION}

    run(body)


def test_heads_are_the_states_nothing_follows(run):
    async def body(pcs: TwoPcs) -> None:
        desk = Pc(pcs, DESK, [pcs.tab()])
        await desk.round()
        [first] = desk.shelf.own_entries()
        second = replace(first, version="b", ancestry=(first.version,))
        other = replace(first, version="c", ancestry=(first.version,))
        assert heads([first, second, second]) == [second]
        assert heads([second, first, other]) == [second, other]

    run(body)


def test_look_finds_each_transcript_there_is(run):
    async def body(pcs: TwoPcs) -> None:
        found = look(pcs.settings.claude_home, [pcs.tab(), pcs.tab(session_id="none")])
        assert set(found) == {SESSION}
        assert found[SESSION][0] == pcs.transcript().stat().st_size

    run(body)


@pytest.mark.parametrize("text", ["always-on\n", "\ufeffalways-on\r\n"])
def test_the_place_is_named_by_setting_or_file(tmp_path, text):
    settings = Settings(data_dir=tmp_path)
    assert settings.sync_store == ""
    (tmp_path / "sync-host.txt").write_text(text, encoding="utf-8", newline="")
    assert settings.sync_store == "always-on"
    assert Settings(data_dir=tmp_path, sync_host="other").sync_store == "other"
