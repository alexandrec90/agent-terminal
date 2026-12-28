"""The restart helper: waits for the app to go, updates it if asked, and starts it again.

Started by the app, detached (`launch_relaunch`), as `python -m agent_terminal.relaunch`,
just before it closes its window. It holds nothing of the app's open, so `git pull` and
`uv sync` can replace any file the app used. How an update went is written to
`Settings.update_result_file` for the next window to show, and everything git and uv said
to `Settings.update_log_file`, on failure too. The app is started again either way: a
failed update leaves the checkout as it was, which still runs.

A detached child inherits the old app's environment, and through it the PATH of the day
the window was first opened. So the helper reads PATH from the registry, as Windows gives
it to a freshly started program: a PATH fixed since then reaches git, uv and the app.
"""

from __future__ import annotations

import argparse
import importlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import IO, Any

from agent_terminal.detached import spawn_detached
from agent_terminal.instance import acquire_instance_lock
from agent_terminal.processes import process_created, runs_on
from agent_terminal.settings import Settings

log = logging.getLogger(__name__)

EXIT_WAIT_SECONDS = 60.0
POLL_SECONDS = 0.2
STEP_TIMEOUT_SECONDS = 600
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
MACHINE_ENVIRONMENT = r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"
USER_ENVIRONMENT = "Environment"
# How long the closed app's process may take to go once its instance lock is free. Ending is
# what frees the lock, so this is only for Windows to finish.
END_GRACE_SECONDS = 2.0
# The next seven are read by `checks/app_updates.py`. The first is the app's own, logged as
# Update is pressed: the time from it to the third is how long the closed app ran on.
ASKED = "update asked for; closing"
UPDATING = "the app has exited; updating"
ENDED = "the closed app has ended"
RUNS_ON = "the closed app is still running"
CANNOT_TELL = "Windows would not say whether the closed app has ended"
REPLACED = "uv sync replaced: %s"
HELD = "%s is still in use though the app has closed"
APP_EXE = "agent-terminal.exe"
# A package whose installed files uv took away: ` - ` for good or for another version, ` ~ `
# to install the same version again.
TAKEN_AWAY = re.compile(r"^ [-~] ([\w.-]+)==", re.MULTILINE)

Run = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class UpdateResult:
    """How an update went, for the window that comes next."""

    ok: bool
    # The step that failed, or the last one, as the user would type it.
    step: str
    detail: str = ""
    at: float = 0.0
    # The installed packages `uv sync` replaced. Most updates replace none, as the app's
    # own code is read from the checkout, and those cannot meet a file in use.
    replaced: tuple[str, ...] = ()


def wait_for_exit(
    lock_file: Path,
    timeout: float = EXIT_WAIT_SECONDS,
    acquire: Callable[[Path], IO[str] | None] = acquire_instance_lock,
    sleep: Callable[[float], None] = time.sleep,
) -> bool:
    """Wait until the app's process has ended, which is what frees its instance lock."""
    waited = 0.0
    while waited < timeout:
        held = acquire(lock_file)
        if held is not None:
            held.close()
            return True
        sleep(POLL_SECONDS)
        waited += POLL_SECONDS
    return False


def app_runs_on(pid: int) -> bool | None:
    """Whether the closed app's process is still there, though its lock is free: it could
    then hold any file an update replaces. `in_use` cannot tell, as a window an update
    opened runs from Python and not from `APP_EXE`. None when Windows would not say."""
    still_there = runs_on(pid, END_GRACE_SECONDS)
    if not still_there:
        return still_there
    started, own = process_created(pid), process_created(os.getpid())
    if started is None or own is None:
        return None
    # A process younger than this one only has the app's old number.
    return started <= own


def log_closed_app(pid: int) -> None:
    """Log what became of the closed app's process."""
    running = app_runs_on(pid)
    if running is None:
        log.warning(CANNOT_TELL)
    elif running:
        log.warning(RUNS_ON)
    else:
        log.info(ENDED)


def registry_path(winreg: Any) -> str | None:
    """PATH as Windows builds it for a new program: the machine's, then the user's, each
    expanded. None when neither can be read."""
    parts = []
    for root, key in (
        (winreg.HKEY_LOCAL_MACHINE, MACHINE_ENVIRONMENT),
        (winreg.HKEY_CURRENT_USER, USER_ENVIRONMENT),
    ):
        try:
            with winreg.OpenKey(root, key) as opened:
                value, _kind = winreg.QueryValueEx(opened, "Path")
        except OSError:
            continue
        if value:
            parts.append(winreg.ExpandEnvironmentStrings(str(value)).strip(";"))
    return ";".join(parts) or None


def fresh_path() -> str | None:
    """The registry's PATH, or None off Windows."""
    try:
        winreg = importlib.import_module("winreg")
    except ImportError:
        return None
    return registry_path(winreg)


def update_steps(branch: str, uv: str | None) -> list[list[str]]:
    """What an update runs, in order."""
    steps = [["git", "pull", "--ff-only", "origin", branch]]
    steps.append([uv or "uv", "sync", "--all-extras"])
    return steps


def apply_update(
    checkout: Path, branch: str, log_file: Path, run: Run = subprocess.run, uv: str | None = None
) -> UpdateResult:
    """Fast-forward the checkout and sync its environment, stopping at the first failure.
    Every step's output goes to `log_file`, overwritten for this run."""
    uv = uv if uv is not None else shutil.which("uv")
    transcript: list[str] = []
    result = UpdateResult(ok=True, step="", at=time.time())
    for step in update_steps(branch, uv):
        shown = " ".join(step)
        transcript.append(f"$ {shown}")
        if step[0] == "uv" and uv is None:
            result = UpdateResult(False, shown, "uv is not on PATH", time.time())
            transcript.append(result.detail)
            break
        try:
            done = run(
                step,
                cwd=checkout,
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=STEP_TIMEOUT_SECONDS,
                creationflags=NO_WINDOW,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            result = UpdateResult(False, shown, str(exc), time.time())
            transcript.append(result.detail)
            break
        said = "\n".join(part for part in (done.stdout, done.stderr) if part).strip()
        transcript.append(said)
        if done.returncode != 0:
            result = UpdateResult(False, shown, said or f"exited {done.returncode}", time.time())
            break
        result = UpdateResult(True, shown, "", time.time(), tuple(TAKEN_AWAY.findall(said)))
    log_file.parent.mkdir(parents=True, exist_ok=True)
    log_file.write_text("\n".join(transcript) + "\n", encoding="utf-8")
    return result


def in_use(program: Path) -> bool:
    """Whether some process still runs `program`: Windows opens no running program for
    writing, and lets no one remove it."""
    try:
        with program.open("r+b"):
            return False
    except PermissionError:
        return True
    except OSError:
        return False


def log_files(result: UpdateResult, exe: Path) -> None:
    """Log what `uv sync` replaced. When it had nothing to replace, log whether it could not
    have, as some process still runs from `exe`. A file just installed is not asked about, as
    a virus scanner may have it open."""
    if result.replaced:
        log.info(REPLACED, ", ".join(result.replaced))
    elif result.ok and in_use(exe):
        log.warning(HELD, exe.name)


def head_commit(checkout: Path, run: Run = subprocess.run) -> str:
    """The checkout's commit, short, or "" if git cannot say."""
    try:
        done = run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=checkout,
            capture_output=True,
            encoding="utf-8",
            timeout=30,
            creationflags=NO_WINDOW,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def update_detail(before: str, after: str) -> str:
    """What a successful update says. The pull often has nothing to do, as `land.py`
    fast-forwards this checkout on every merge; the restart is still what brings the
    window onto that commit."""
    return f"{before} → {after}" if before != after else f"now running {after}"


def relaunch_argv(python: str) -> list[str]:
    """How the app is started again."""
    return [python, "-m", "agent_terminal"]


def launch_relaunch(settings: Settings, checkout: Path, update: bool) -> int:
    """Start this helper for the running app. Returns its pid."""
    argv = [sys.executable, "-m", "agent_terminal.relaunch", "--checkout", str(checkout)]
    argv += ["--app-pid", str(os.getpid())]
    if update:
        argv.append("--update")
        log.info(ASKED)
    return spawn_detached(argv, checkout)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="agent_terminal.relaunch")
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--update", action="store_true")
    # Not required: an app started before a pull that brought this in does not send it.
    parser.add_argument("--app-pid", type=int)
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    """Wait, update, start the app again."""
    args = parse_args(sys.argv[1:] if argv is None else argv)
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(
        filename=settings.log_file,
        level=logging.INFO,
        format="%(asctime)s %(levelname)s relaunch: %(message)s",
    )
    if not wait_for_exit(settings.lock_file):
        log.error("the app did not exit in %.0fs; not starting another", EXIT_WAIT_SECONDS)
        return 1
    path = fresh_path()
    if path:
        os.environ["PATH"] = path
    if args.update:
        log.info(UPDATING)
        if args.app_pid is not None:
            log_closed_app(args.app_pid)
        before = head_commit(args.checkout)
        result = apply_update(args.checkout, settings.update_branch, settings.update_log_file)
        log_files(result, Path(sys.executable).with_name(APP_EXE))
        after = head_commit(args.checkout)
        detail = result.detail if not result.ok else update_detail(before, after)
        record = {**asdict(result), "detail": detail, "log": str(settings.update_log_file)}
        settings.update_result_file.write_text(json.dumps(record), encoding="utf-8")
        log.info("update %s: %s", "done" if result.ok else "failed", detail)
    spawn_detached(relaunch_argv(sys.executable), args.checkout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
