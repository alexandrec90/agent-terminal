"""Whether Dependabot's pre-commit PRs came grouped, from the repository's own PR list.

Run by the acceptance check beside it: `python hook_bumps.py <checkout>`, which prints
`name = value` lines. It only reads. Stdlib only. Tested in `tests/test_hook_bumps_check.py`.
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
from collections.abc import Iterable, Mapping

# When the group by name reached main (#172).
GROUPED_SINCE = "2026-12-24T09:06:36Z"
BRANCH = "dependabot/pre_commit/"
GROUP = BRANCH + "minor-and-patch-"
# Seconds between tries: on 2026-12-28 one `gh` call that exited 1 turned the check red.
RETRY_DELAYS = (5, 20)


def report(prs: Iterable[Mapping[str, str]]) -> list[str]:
    """Every hook counts: the group takes them all by name (`pre-commit-hooks` since #174),
    majors included, so any hook's PR of its own is one the group failed to take."""
    heads = [
        pr["headRefName"]
        for pr in prs
        if pr["createdAt"] > GROUPED_SINCE and pr["headRefName"].startswith(BRANCH)
    ]
    alone = [head for head in heads if not head.startswith(GROUP)]
    return [f"hook_bumps = {len(heads)}", f"hook_bumps_left_out_of_the_group = {len(alone)}"]


def pause(seconds: float) -> None:
    time.sleep(seconds)


def ask(checkout: str) -> tuple[str, str]:
    """One `gh pr list`: `(its answer, why there is none)`, one of them empty."""
    try:
        listed = subprocess.run(
            [
                *("gh", "pr", "list", "--state", "all", "--limit", "200"),
                *("--author", "app/dependabot", "--json", "headRefName,createdAt"),
            ],
            cwd=checkout,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "", "gh pr list timed out"
    if listed.returncode:
        said = " ".join(listed.stderr.split()) or "said nothing"
        return "", f"gh pr list exited {listed.returncode}: {said}"
    return listed.stdout, ""


def main(argv: list[str]) -> int:
    answer, why = ask(argv[0])
    for seconds in RETRY_DELAYS:
        if not why:
            break
        print(f"{why}; asking again in {seconds} s", file=sys.stderr)
        pause(seconds)
        answer, why = ask(argv[0])
    if why:
        # Last, and in `gh`'s words: the runner quotes the last line, and holds a check
        # that GitHub refused for the account's rate limit rather than failing it.
        print(why, file=sys.stderr)
        return 1
    print("\n".join(report(json.loads(answer))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
