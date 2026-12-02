from __future__ import annotations

import asyncio
import json
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest

from agent_terminal import productivity
from agent_terminal.own_prs import Evidence
from agent_terminal.productivity import (
    CreatedPr,
    Productivity,
    count_prompts,
    count_prompts_by_project,
    count_prs,
    count_prs_by_project,
    describe,
    fetch_prs,
    is_prompt,
    load_prs,
    mark_own,
    parse_page,
    project_of,
    repository_of,
    save_prs,
    summarize,
)
from agent_terminal.prs import Gh, GhError, GhMissing
from agent_terminal.settings import Settings

TODAY = date(2026, 11, 25)
YESTERDAY = TODAY - timedelta(days=1)


def history_line(text: str, day: date = TODAY, hour: int = 12) -> str:
    """A record as Claude Code 2.1 writes it."""
    at = datetime(day.year, day.month, day.day, hour)
    return json.dumps(
        {
            "display": text,
            "pastedContents": {},
            "timestamp": int(at.timestamp() * 1000),
            "project": "C:\\code",
            "sessionId": "s",
        }
    )


def stamp(minute: int) -> str:
    return (datetime(2026, 11, 20) + timedelta(minutes=minute)).strftime("%Y-%m-%dT%H:%M:%SZ")


def reply(prs: list[CreatedPr], following: str | None = None) -> str:
    nodes = [{"url": p.url, "createdAt": p.created_at, "headRefName": p.head} for p in prs]
    info = {"hasNextPage": following is not None, "endCursor": following}
    return json.dumps({"data": {"viewer": {"pullRequests": {"pageInfo": info, "nodes": nodes}}}})


class FakeGh:
    """Answers the list the way GitHub does: newest first, a page at a time, each page's
    cursor naming where the next begins."""

    def __init__(self, prs: list[CreatedPr] | None = None, error: Exception | None = None) -> None:
        self.prs = prs or []
        self.error = error
        self.cursors: list[str | None] = []

    def run(self, _where: Path, *args: str) -> str:
        if self.error:
            raise self.error
        assert any(arg.startswith("query=") for arg in args)
        cursor = next((arg[len("cursor=") :] for arg in args if arg.startswith("cursor=")), None)
        self.cursors.append(cursor)
        newest_first = sorted(self.prs, key=lambda pr: pr.created_at, reverse=True)
        start = int(cursor) if cursor is not None else 0
        end = start + productivity.PAGE_SIZE
        following = str(end) if end < len(newest_first) else None
        return reply(newest_first[start:end], following)


@pytest.mark.parametrize(
    ("text", "counted"),
    [
        ("fix the tests", True),
        ("/land", True),
        ("/ship now", True),
        ("/clear", False),
        ("/model opus", False),
        ("", False),
        ("   ", False),
        ("You are a fixer session, dispatched by the fix pass. Read", False),
    ],
)
def test_is_prompt(text, counted):
    assert is_prompt(text) is counted


def test_prompts_are_counted_by_local_day():
    lines = [
        history_line("a", YESTERDAY, hour=23),
        history_line("b", TODAY, hour=0),
        history_line("c"),
        history_line("/clear"),
    ]
    assert count_prompts(lines) == {YESTERDAY: 1, TODAY: 2}


def test_lines_that_are_not_records_are_skipped():
    lines = ["", "{half", "[]", '{"display": 1, "timestamp": 1}', '{"display": "x"}']
    assert count_prompts([*lines, history_line("a")]) == {TODAY: 1}


ROOT = "C:\\Users\\me\\vs-code"


@pytest.mark.parametrize(
    ("folder", "project"),
    [
        ("C:\\Users\\me\\vs-code\\Agent-Terminal", "agent-terminal"),
        ("C:\\Users\\me\\vs-code\\agent-terminal\\scripts\\hooks", "agent-terminal"),
        ("C:\\Users\\me\\vs-code\\agent-terminal\\.claude\\worktrees\\x", "agent-terminal"),
        ("c:\\users\\me\\VS-CODE\\devkit", "devkit"),
        ("D:\\elsewhere\\tool\\.claude\\worktrees\\y\\src", "tool"),
        ("D:\\elsewhere\\tool", "tool"),
        ("C:\\Users\\me\\vs-code", "vs-code"),
        ("C:\\", "c:\\"),
        ("", ""),
    ],
)
def test_a_folder_is_counted_for_its_project(folder, project):
    assert project_of(folder, ROOT) == project


def test_prompts_are_counted_by_project_and_day():
    def line(text: str, folder: str, day: date = TODAY) -> str:
        record = json.loads(history_line(text, day))
        record["project"] = folder
        return json.dumps(record)

    worktree = f"{ROOT}\\agent-terminal\\.claude\\worktrees\\x"
    lines = [
        line("a", f"{ROOT}\\agent-terminal"),
        line("b", worktree),
        line("c", worktree, YESTERDAY),
        line("/clear", worktree),
        line("d", f"{ROOT}\\devkit"),
        line("e", ""),
        history_line("f").replace('"project"', '"elsewhere"'),
        "{half",
    ]
    assert count_prompts_by_project(lines, ROOT) == {
        "agent-terminal": {TODAY: 2, YESTERDAY: 1},
        "devkit": {TODAY: 1},
    }


@pytest.mark.parametrize(
    ("url", "repository"),
    [
        ("https://github.com/o/Agent-Terminal/pull/1", "agent-terminal"),
        ("https://github.com/o", ""),
        ("1", ""),
    ],
)
def test_a_pr_is_counted_for_its_repository(url, repository):
    assert repository_of(url) == repository


def test_only_the_users_own_prs_are_counted_by_project():
    at = datetime(2026, 11, 25, 12).astimezone().isoformat()
    prs = [
        CreatedPr("https://github.com/o/a/pull/1", at, "x", own=True),
        CreatedPr("https://github.com/o/a/pull/2", at, "y", own=True),
        CreatedPr("https://github.com/o/b/pull/1", at, "z"),
        CreatedPr("no-url", at, "w", own=True),
    ]
    assert count_prs_by_project(prs) == {"a": {TODAY: 2}}


def test_each_project_is_described_over_the_totals_days():
    message = describe(
        {YESTERDAY: 3},
        {date(2026, 11, 23): 1, TODAY: 1},
        TODAY,
        {"a": {YESTERDAY: 2}, "b": {YESTERDAY: 1}},
        {"a": {date(2026, 11, 23): 1}, "c": {TODAY: 1}},
    )
    assert sorted(message["projects"]) == ["a", "b", "c"]
    a = message["projects"]["a"]
    assert a["days"] == [
        {"day": "2026-11-23", "prompts": None, "prs": 1},
        {"day": "2026-11-24", "prompts": 2, "prs": 0},
        {"day": "2026-11-25", "prompts": 0, "prs": 0},
    ]
    assert a["prompts"]["record"] == 2
    assert message["projects"]["c"]["prs"]["today"] == 1
    assert message["projects"]["c"]["prompts"]["today"] == 0


def test_before_github_answers_no_project_has_prs():
    message = describe({TODAY: 1}, None, TODAY, {"a": {TODAY: 1}}, None)
    assert message["projects"]["a"]["prs"] is None
    assert message["projects"]["a"]["prompts"]["today"] == 1


def test_with_nothing_there_are_no_projects():
    assert describe({}, {}, TODAY)["projects"] == {}


def test_only_the_users_own_prs_are_counted():
    at = datetime(2026, 11, 25, 12).astimezone().isoformat()
    prs = [CreatedPr("1", at, "a", own=True), CreatedPr("2", at, "b")]
    assert count_prs(prs) == {TODAY: 1}


def test_a_mark_outlives_its_evidence():
    evidence = Evidence(links={"1": datetime.fromisoformat(stamp(0)).timestamp()})
    prs = {url: CreatedPr(url, stamp(0), "h") for url in ("1", "2")}
    marked = mark_own(prs, evidence)
    assert {url for url, pr in marked.items() if pr.own} == {"1"}
    assert mark_own(marked, Evidence()) == marked


def test_a_known_pr_fetched_again_keeps_its_mark():
    known = {"1": CreatedPr("1", stamp(0), "h", own=True)}
    assert fetch_prs(FakeGh([CreatedPr("1", stamp(0), "h")]), Path(), known) == known


@pytest.mark.parametrize(
    "text",
    [
        "",
        "{}",
        '{"data": {"viewer": null}}',
        '{"data": {"viewer": {"pullRequests": {"nodes": []}}}}',
        '{"data": {"viewer": {"pullRequests": {"pageInfo": {"hasNextPage": true,'
        ' "endCursor": 7}, "nodes": []}}}}',
        reply([CreatedPr("1", "soon", "h")]),
    ],
)
def test_an_unexpected_reply_is_an_error(text):
    with pytest.raises(GhError, match="unexpected reply"):
        parse_page(text)


def test_a_page_names_the_next():
    pr = CreatedPr("1", stamp(0), "h")
    assert parse_page(reply([pr], "abc")) == ([pr], "abc")
    assert parse_page(reply([pr])) == ([pr], None)


def test_with_nothing_known_every_page_is_fetched():
    count = 2 * productivity.PAGE_SIZE + 3
    gh = FakeGh([CreatedPr(str(n), stamp(n), "h") for n in range(count)])
    assert len(fetch_prs(gh, Path(), {})) == count
    assert gh.cursors == [None, str(productivity.PAGE_SIZE), str(2 * productivity.PAGE_SIZE)]


def test_paging_stops_once_past_what_is_known():
    count = 3 * productivity.PAGE_SIZE
    prs = [CreatedPr(str(n), stamp(n), "h") for n in range(count)]
    known = {"old": CreatedPr("old", stamp(count - 10), "h")}
    gh = FakeGh(prs)
    found = fetch_prs(gh, Path(), known)
    assert gh.cursors == [None]
    assert {str(n) for n in range(count - 9, count)} <= set(found)


def test_a_pr_opened_just_before_the_newest_known_is_still_found():
    """The list is read a little past the newest known, not exactly to it."""
    known = {"newest": CreatedPr("newest", stamp(10), "h")}
    # The first page ends a minute before the newest known; the second holds one more.
    first = [CreatedPr(str(n), stamp(9), "h") for n in range(productivity.PAGE_SIZE - 1)]
    late = CreatedPr("late", stamp(8), "h")
    gh = FakeGh([known["newest"], *first, late])
    assert "late" in fetch_prs(gh, Path(), known)
    assert len(gh.cursors) == 2


def test_an_empty_list_is_what_was_known():
    known = {"1": CreatedPr("1", stamp(0), "h", own=True)}
    assert fetch_prs(FakeGh(), Path(), known) == known


def test_a_pr_github_search_has_not_indexed_is_found():
    """Regression: the search index lagged new PRs by an hour, so a day's count read 0."""
    known = {"old": CreatedPr("old", "2026-12-02T07:18:17Z", "h")}
    new = CreatedPr("new", "2026-12-02T16:48:53Z", "worktree-x")
    assert set(fetch_prs(FakeGh([new, known["old"]]), Path(), known)) == {"old", "new"}


def test_prs_survive_a_save(tmp_path):
    path = tmp_path / "data" / "prs.json"
    prs = {"1": CreatedPr("1", stamp(0), "h")}
    save_prs(path, prs)
    assert load_prs(path) == prs


@pytest.mark.parametrize("text", [None, "{bad", "[[1]]", '[["1", "soon", "h"]]', "3"])
def test_unreadable_saved_prs_are_fetched_afresh(tmp_path, text):
    path = tmp_path / "prs.json"
    if text is not None:
        path.write_text(text, encoding="utf-8")
    assert load_prs(path) == {}


def test_the_average_leaves_out_today_and_days_off():
    counts = {date(2026, 11, 20): 4, date(2026, 11, 21): 0, YESTERDAY: 7, TODAY: 1}
    assert summarize(counts, TODAY) == {
        "today": 1,
        "average": 5.5,
        "record": 7,
        "record_day": "2026-11-24",
    }


def test_today_can_be_the_record_but_a_tie_is_the_first_days():
    assert summarize({YESTERDAY: 2, TODAY: 3}, TODAY)["record_day"] == "2026-11-25"
    assert summarize({YESTERDAY: 3, TODAY: 3}, TODAY)["record_day"] == "2026-11-24"


def test_nothing_yet():
    assert summarize({}, TODAY) == {"today": 0, "average": None, "record": 0, "record_day": None}


def test_every_day_is_described_and_one_not_recorded_is_null():
    message = describe({YESTERDAY: 2}, {date(2026, 11, 23): 1}, TODAY)
    assert message["days"] == [
        {"day": "2026-11-23", "prompts": None, "prs": 1},
        {"day": "2026-11-24", "prompts": 2, "prs": 0},
        {"day": "2026-11-25", "prompts": 0, "prs": 0},
    ]


def test_before_github_answers_there_are_no_prs_to_show():
    message = describe({}, None, TODAY)
    assert message["prs"] is None
    assert message["days"] == [{"day": "2026-11-25", "prompts": 0, "prs": None}]


def settings_in(tmp_path: Path) -> Settings:
    (tmp_path / "claude").mkdir()
    return Settings(
        projects_root=tmp_path,
        data_dir=tmp_path / "data",
        claude_home=tmp_path / "claude",
        gh_command=str(tmp_path / "no-gh"),
    )


def drive(tmp_path: Path, gh: FakeGh, body) -> list[dict]:
    sent: list[dict] = []

    async def run() -> None:
        counts = Productivity(
            settings_in(tmp_path),
            sent.append,
            asyncio.get_running_loop(),
            gh=cast(Gh, gh),
            today=lambda: TODAY,
        )
        try:
            await body(counts)
        finally:
            counts.stop()

    asyncio.run(run())
    return sent


def test_a_new_prompt_is_sent_and_no_change_is_not(tmp_path):
    async def body(counts):
        history = tmp_path / "claude" / "history.jsonl"
        history.write_text(history_line("a") + "\n", encoding="utf-8")
        await counts.scan_prompts()
        await counts.scan_prompts()
        with history.open("a", encoding="utf-8") as handle:
            handle.write(history_line("b") + "\n")
        await counts.scan_prompts()

    sent = drive(tmp_path, FakeGh(), body)
    assert [message["prompts"]["today"] for message in sent] == [1, 2]
    # history_line types every prompt in C:\code.
    assert sent[-1]["projects"]["code"]["prompts"]["today"] == 2


def test_without_a_history_there_are_no_prompts(tmp_path):
    sent = drive(tmp_path, FakeGh(), lambda counts: counts.scan_prompts())
    assert sent[0]["prompts"]["record"] == 0


def test_prs_are_sent_and_saved(tmp_path):
    url = "https://github.com/o/demo/pull/1"
    pr = CreatedPr(url, "2026-11-25T12:00:00Z", "worktree-x")
    robot = CreatedPr("2", "2026-11-25T12:00:00Z", "agent/auto/upgrade")
    record = json.loads(history_line("a", YESTERDAY - timedelta(days=1)))
    record["project"] = "C:\\code\\demo\\.claude\\worktrees\\x"

    async def body(counts):
        history = tmp_path / "claude" / "history.jsonl"
        history.write_text(json.dumps(record) + "\n", encoding="utf-8")
        await counts.poll_prs()

    sent = drive(tmp_path, FakeGh([pr, robot]), body)
    assert sent[-1]["prs"]["record"] == 1
    assert sent[-1]["projects"]["demo"]["prs"]["today"] == 1
    saved = load_prs(tmp_path / "data" / "created-prs.json")
    assert {key: entry.own for key, entry in saved.items()} == {url: True, "2": False}


def test_saved_prs_show_while_github_cannot_be_reached(tmp_path):
    save_prs(tmp_path / "data" / "created-prs.json", {"1": CreatedPr("1", stamp(0), "h", True)})
    sent = drive(tmp_path, FakeGh(error=GhError("offline")), lambda counts: counts.poll_prs())
    assert sent[-1]["prs"]["record"] == 1


def test_a_failure_is_logged_once(tmp_path, caplog):
    async def body(counts):
        await counts.poll_prs()
        await counts.poll_prs()

    assert drive(tmp_path, FakeGh(error=GhError("offline")), body) == []
    assert caplog.text.count("offline") == 1


def test_without_gh_it_is_not_asked_again(tmp_path):
    gh = FakeGh(error=GhMissing("no gh"))

    async def body(counts):
        await counts.poll_prs()
        gh.error = None
        await counts.poll_prs()

    drive(tmp_path, gh, body)
    assert gh.cursors == []


def test_a_page_that_reloads_is_told_again(tmp_path):
    async def body(counts):
        await counts.handlers()["productivity"]({})
        for _ in range(200):
            if counts._sent and counts._sent["prs"]:
                break
            await asyncio.sleep(0.01)
        await counts.handlers()["productivity"]({})

    sent = drive(tmp_path, FakeGh(), body)
    assert sent[-1] == sent[-2]
    assert sent[-1]["prs"]["today"] == 0
