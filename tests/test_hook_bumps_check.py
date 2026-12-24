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
