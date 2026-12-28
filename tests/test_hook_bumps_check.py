"""The acceptance check's reading of Dependabot's PRs (`checks/hook_bumps.py`)."""

import importlib.util
import json
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "checks" / "hook_bumps.py"
spec = importlib.util.spec_from_file_location("hook_bumps_check", SCRIPT)
assert spec is not None and spec.loader is not None
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)

# #168's branch, as Dependabot named it.
ALONE = "dependabot/pre_commit/https-/github.com/astral-sh/ruff-pre-commit-0.17.8"
GROUPED = "dependabot/pre_commit/minor-and-patch-467bc60dd5"


def pr(head: str, created: str = "2026-12-31T22:00:00Z") -> dict[str, str]:
    return {"headRefName": head, "createdAt": created}


def values(*prs: dict[str, str]) -> list[int]:
    return [int(row.split(" = ")[1]) for row in check.report(prs)]


def test_a_grouped_bump_is_counted():
    assert values(pr(GROUPED)) == [1, 0]


def test_a_bump_of_its_own_was_left_out_of_the_group():
    assert values(pr(GROUPED), pr(ALONE)) == [2, 1]


def test_prs_from_before_the_group_by_name_are_passed_over():
    assert values(pr(ALONE, "2026-12-24T06:49:32Z")) == [0, 0]


def test_no_hook_is_excused_from_the_group():
    # `pre-commit-hooks` once was, so a minor of it in a PR of its own went unseen.
    minor = "dependabot/pre_commit/https-/github.com/pre-commit/pre-commit-hooks-6.1.0"
    assert values(pr(minor)) == [1, 1]


def test_other_ecosystems_are_passed_over():
    assert values(pr("dependabot/uv/minor-and-patch-1"), pr("dependabot/uv/ruff-1.0.0")) == [0, 0]


def answers(monkeypatch, *replies) -> list[float]:
    """`gh` gives `replies` in turn; the pauses taken between them are returned."""
    left = list(replies)
    pauses: list[float] = []

    def run(argv, **_options):
        reply = left.pop(0)
        if isinstance(reply, Exception):
            raise reply
        code, out, err = reply
        # As the real one: `check=True` raises, and its message leaves `stderr` out.
        if _options.get("check") and code:
            raise subprocess.CalledProcessError(code, argv, out, err)
        return subprocess.CompletedProcess(argv, code, out, err)

    monkeypatch.setattr(check.subprocess, "run", run)
    monkeypatch.setattr(check, "pause", pauses.append, raising=False)
    return pauses


def test_one_failed_gh_call_is_asked_again(tmp_path, monkeypatch, capsys):
    # 2026-12-28 13:42: `gh` exited 1 once, and the check was red with nothing measured.
    pauses = answers(monkeypatch, (1, "", "HTTP 502"), (0, json.dumps([pr(GROUPED)]), ""))
    assert check.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "hook_bumps = 1"
    assert len(pauses) == 1


def test_a_gh_call_that_hangs_is_asked_again(tmp_path, monkeypatch, capsys):
    answers(monkeypatch, subprocess.TimeoutExpired("gh", 1), (0, "[]", ""))
    assert check.main([str(tmp_path)]) == 0
    assert capsys.readouterr().out.splitlines()[0] == "hook_bumps = 0"


def test_gh_that_never_answers_fails_in_its_own_words(tmp_path, monkeypatch, capsys):
    # The runner reads the last line, and holds the check when it names the rate limit.
    refusal = "GraphQL: API rate limit already exceeded for user ID 1."
    pauses = answers(monkeypatch, *[(1, "", refusal + "\n")] * 3)
    assert check.main([str(tmp_path)]) == 1
    printed = capsys.readouterr()
    assert printed.out == ""
    assert printed.err.splitlines()[-1] == f"gh pr list exited 1: {refusal}"
    assert len(pauses) == 2


def test_gh_that_fails_without_a_word_says_its_exit_code(tmp_path, monkeypatch, capsys):
    answers(monkeypatch, *[(4, "", "")] * 3)
    assert check.main([str(tmp_path)]) == 1
    assert capsys.readouterr().err.splitlines()[-1] == "gh pr list exited 4: said nothing"


def test_main_asks_gh_in_the_checkout(tmp_path, monkeypatch, capsys):
    asked = []

    def run(argv, **options):
        asked.append((argv[:3], options["cwd"]))
        return subprocess.CompletedProcess(argv, 0, json.dumps([pr(GROUPED)]), "")

    monkeypatch.setattr(check.subprocess, "run", run)
    assert check.main([str(tmp_path)]) == 0
    assert asked == [(["gh", "pr", "list"], str(tmp_path))]
    assert capsys.readouterr().out.splitlines() == [
        "hook_bumps = 1",
        "hook_bumps_left_out_of_the_group = 0",
    ]
