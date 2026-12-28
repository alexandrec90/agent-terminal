import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_terminal import relaunch as module
from agent_terminal.instance import acquire_instance_lock
from agent_terminal.relaunch import (
    APP_EXE,
    ASKED,
    CANNOT_TELL,
    ENDED,
    HELD,
    MACHINE_ENVIRONMENT,
    REPLACED,
    RUNS_ON,
    UPDATING,
    USER_ENVIRONMENT,
    UpdateResult,
    app_runs_on,
    apply_update,
    fresh_path,
    head_commit,
    in_use,
    launch_relaunch,
    log_closed_app,
    log_files,
    main,
    parse_args,
    registry_path,
    relaunch_argv,
    update_detail,
    update_steps,
    wait_for_exit,
)
from agent_terminal.settings import Settings


@pytest.fixture(autouse=True)
def no_registry(monkeypatch):
    """`main` reads the real registry on Windows: no test may change this run's PATH."""
    monkeypatch.setattr(module, "fresh_path", lambda: None)


class FakeKey:
    def __init__(self, value: str | None) -> None:
        self.value = value

    def __enter__(self) -> "FakeKey":
        return self

    def __exit__(self, *_: object) -> None:
        return None


class FakeWinreg:
    """`winreg` over a dict of `(root, key)` to the key's `Path` value."""

    HKEY_LOCAL_MACHINE = "HKLM"
    HKEY_CURRENT_USER = "HKCU"

    def __init__(self, paths: dict[tuple[str, str], str | None]) -> None:
        self.paths = paths

    def OpenKey(self, root: str, key: str) -> FakeKey:
        if (root, key) not in self.paths:
            raise FileNotFoundError(key)
        return FakeKey(self.paths[(root, key)])

    def QueryValueEx(self, key: FakeKey, name: str) -> tuple[str, int]:
        if key.value is None:
            raise FileNotFoundError(name)
        return key.value, 2

    def ExpandEnvironmentStrings(self, value: str) -> str:
        return value.replace("%SystemRoot%", r"C:\Windows")


def test_registry_path_is_the_machines_then_the_users_expanded():
    winreg = FakeWinreg(
        {
            ("HKLM", MACHINE_ENVIRONMENT): r"%SystemRoot%\system32;C:\Program Files\Git\cmd;",
            ("HKCU", USER_ENVIRONMENT): r"C:\Users\me\.local\bin",
        }
    )
    assert registry_path(winreg) == (
        r"C:\Windows\system32;C:\Program Files\Git\cmd;C:\Users\me\.local\bin"
    )


def test_registry_path_keeps_whichever_half_it_can_read():
    winreg = FakeWinreg(
        {("HKLM", MACHINE_ENVIRONMENT): r"C:\Windows", ("HKCU", USER_ENVIRONMENT): None}
    )
    assert registry_path(winreg) == r"C:\Windows"


def test_registry_path_with_nothing_readable_is_none():
    assert registry_path(FakeWinreg({})) is None


def test_fresh_path_off_windows_is_none(monkeypatch):
    def no_winreg(name: str) -> Any:
        raise ImportError(name)

    monkeypatch.setattr(module.importlib, "import_module", no_winreg)
    assert fresh_path() is None


def test_fresh_path_reads_winreg(monkeypatch):
    winreg = FakeWinreg({("HKLM", MACHINE_ENVIRONMENT): r"C:\Windows"})
    monkeypatch.setattr(module.importlib, "import_module", lambda _name: winreg)
    assert fresh_path() == r"C:\Windows"


def test_main_hands_the_registrys_path_to_the_app(tmp_path, monkeypatch):
    # The old window's PATH had a broken entry; the registry's has since been fixed.
    monkeypatch.setenv("AGENT_TERMINAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", 'C:\\Program Files\\WireGuard";C:\\Program Files\\Git\\cmd')
    monkeypatch.setattr(module, "fresh_path", lambda: r"C:\Program Files\Git\cmd")
    seen: list[str] = []
    monkeypatch.setattr(
        module, "spawn_detached", lambda _argv, _cwd: seen.append(os.environ["PATH"]) or 1
    )
    assert main(["--checkout", str(tmp_path)]) == 0
    assert seen == [r"C:\Program Files\Git\cmd"]


def test_main_keeps_its_path_when_the_registry_says_nothing(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TERMINAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin")
    seen: list[str] = []
    monkeypatch.setattr(
        module, "spawn_detached", lambda _argv, _cwd: seen.append(os.environ["PATH"]) or 1
    )
    assert main(["--checkout", str(tmp_path)]) == 0
    assert seen == ["/usr/bin"]


class Steps:
    """A `subprocess.run` that fails the step whose first word is in `failing`."""

    def __init__(self, failing: str = "", output: str = "ok") -> None:
        self.failing = failing
        self.output = output
        self.calls: list[list[str]] = []

    def __call__(self, argv: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append(argv)
        if argv[1] == self.failing:
            return subprocess.CompletedProcess(argv, 1, "", f"{argv[1]} refused")
        return subprocess.CompletedProcess(argv, 0, self.output, "")


def test_wait_for_exit_returns_once_the_lock_is_free(tmp_path):
    lock = tmp_path / "app.lock"
    assert wait_for_exit(lock, timeout=1)


def test_wait_for_exit_gives_up_on_an_app_that_stays(tmp_path):
    lock = tmp_path / "app.lock"
    held = acquire_instance_lock(lock)
    try:
        assert not wait_for_exit(lock, timeout=0.5, sleep=lambda _s: None)
    finally:
        assert held is not None
        held.close()


def test_the_steps_fast_forward_then_sync():
    assert update_steps("main", "C:/uv.exe") == [
        ["git", "pull", "--ff-only", "origin", "main"],
        ["C:/uv.exe", "sync", "--all-extras"],
    ]


def test_nothing_makes_an_update_rebuild_the_venv_it_runs_from():
    """The helper and the session host run from the checkout's .venv. With a pin file that
    names another Python, `uv sync` empties that .venv, fails on the running python.exe,
    and the app has no packages left to start with. `.devkit.toml` holds the pin."""
    root = Path(module.__file__).resolve().parents[1]
    assert not [name for name in (".python-version", ".python-versions") if (root / name).exists()]
    assert "--python" not in update_steps("main", "uv")[1]


def test_an_update_runs_every_step_and_logs_them(tmp_path):
    run = Steps()
    log_file = tmp_path / "update.log"
    result = apply_update(tmp_path, "main", log_file, run=run, uv="uv")
    assert result.ok
    assert [call[1] for call in run.calls] == ["pull", "sync"]
    assert "$ git pull --ff-only origin main" in log_file.read_text(encoding="utf-8")


# What uv 0.14 printed on 2026-12-27 for a rebuilt app, with a bump and a new package added.
SYNCED = """Resolved 49 packages in 1ms
Prepared 1 package in 1.75s
Uninstalled 2 packages in 2ms
Installed 3 packages in 16ms
 ~ agent-terminal==0.1.0 (from file:///C:/vs-code/agent-terminal)
 - ruff==0.17.6
 + ruff==0.17.7
 + new-one==1.0"""


def test_an_update_says_which_installed_packages_it_replaced(tmp_path):
    log_file = tmp_path / "update.log"
    result = apply_update(tmp_path, "main", log_file, run=Steps(output=SYNCED), uv="uv")
    assert result.replaced == ("agent-terminal", "ruff")
    nothing = Steps(output="Resolved 49 packages in 39ms\nChecked 49 packages in 103ms")
    assert apply_update(tmp_path, "main", log_file, run=nothing, uv="uv").replaced == ()


def test_a_program_is_in_use_while_it_cannot_be_written(tmp_path, monkeypatch):
    exe = tmp_path / APP_EXE
    assert not in_use(exe), "none is installed off Windows"
    exe.write_bytes(b"MZ")
    assert not in_use(exe)
    assert exe.read_bytes() == b"MZ"

    def refused(*_: Any) -> None:
        raise PermissionError(13, "in use")

    monkeypatch.setattr(Path, "open", refused)
    assert in_use(exe)


@pytest.mark.ci_e2e
def test_a_running_program_is_in_use(tmp_path):
    """Only Windows locks a running program."""
    exe = tmp_path / "waits.exe"
    shutil.copy(Path(os.environ["SystemRoot"]) / "System32" / "ping.exe", exe)
    running = subprocess.Popen(
        [str(exe), "-n", "60", "127.0.0.1"],
        stdout=subprocess.DEVNULL,
        creationflags=module.NO_WINDOW,
    )
    try:
        assert in_use(exe)
    finally:
        running.kill()
        running.wait()


def test_what_an_update_did_to_the_files_is_logged(tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO")
    exe = tmp_path / APP_EXE
    monkeypatch.setattr(module, "in_use", lambda _exe: True)
    log_files(UpdateResult(True, "sync", replaced=("agent-terminal", "ruff")), exe)
    log_files(UpdateResult(True, "sync"), exe)
    log_files(UpdateResult(False, "sync", "refused"), exe)
    monkeypatch.setattr(module, "in_use", lambda _exe: False)
    log_files(UpdateResult(True, "sync"), exe)
    assert caplog.messages == [REPLACED % "agent-terminal, ruff", HELD % APP_EXE]


@pytest.mark.parametrize(
    ("app_started", "own_started", "still_there", "expected"),
    [
        (100, 200, True, True),
        (100, 200, False, False),
        (None, 200, False, False),
        (300, 200, True, False),  # a later process that was given the app's number
        # Not being told is not being told it ended.
        (100, 200, None, None),
        (None, 200, True, None),
        (100, None, True, None),
    ],
)
def test_whether_the_closed_app_runs_on(
    monkeypatch, app_started, own_started, still_there, expected
):
    started = {7: app_started, os.getpid(): own_started}
    monkeypatch.setattr(module, "process_created", started.get)
    monkeypatch.setattr(module, "runs_on", lambda _pid, _seconds: still_there)
    assert app_runs_on(7) is expected


def test_an_app_windows_will_not_speak_of_is_not_logged_as_ended(monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setattr(module, "runs_on", lambda _pid, _seconds: None)
    log_closed_app(7)
    assert caplog.messages == [CANNOT_TELL]


@pytest.mark.ci_e2e
def test_a_real_app_that_runs_on_is_seen_though_it_is_not_the_exe(tmp_path):
    """The window an update opened is `python -m agent_terminal`. A helper started after
    it, as the real one is, sees it running, and then sees it gone."""
    ask = "import sys; from agent_terminal.relaunch import app_runs_on as r; print(r(int(sys.argv[1])))"
    app = subprocess.Popen(
        [sys.executable, "-c", "import os; print(os.getpid(), flush=True); input()"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    assert app.stdout is not None
    pid = app.stdout.readline().strip()

    def helper_says() -> str:
        argv = [sys.executable, "-c", ask, pid]
        return subprocess.run(argv, capture_output=True, text=True, check=True).stdout.strip()

    try:
        assert helper_says() == "True"
    finally:
        app.communicate("\n")
    assert helper_says() == "False"


def test_an_update_stops_at_the_first_failure(tmp_path):
    run = Steps(failing="pull")
    log_file = tmp_path / "update.log"
    result = apply_update(tmp_path, "main", log_file, run=run, uv="uv")
    assert not result.ok
    assert result.step == "git pull --ff-only origin main"
    assert result.detail == "pull refused"
    assert len(run.calls) == 1
    assert "pull refused" in log_file.read_text(encoding="utf-8")


def test_an_update_without_uv_fails_at_the_sync(tmp_path, monkeypatch):
    monkeypatch.setattr(module.shutil, "which", lambda _name: None)
    result = apply_update(tmp_path, "main", tmp_path / "update.log", run=Steps())
    assert not result.ok
    assert result.detail == "uv is not on PATH"


def test_a_step_that_cannot_run_fails_the_update(tmp_path):
    def missing(*_: Any, **__: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("git")

    result = apply_update(tmp_path, "main", tmp_path / "update.log", run=missing, uv="uv")
    assert result == UpdateResult(False, "git pull --ff-only origin main", "git", result.at)


def test_head_commit(tmp_path):
    assert head_commit(tmp_path, run=Steps(output="abc123\n")) == "abc123"
    assert head_commit(tmp_path, run=Steps(failing="rev-parse")) == ""


def test_relaunch_runs_the_package():
    assert relaunch_argv("py") == ["py", "-m", "agent_terminal"]


@pytest.mark.parametrize(("update", "said"), [(True, [ASKED]), (False, [])])
def test_the_press_of_update_is_logged_before_the_helper_starts(
    tmp_path, monkeypatch, caplog, update, said
):
    """A helper that dies at once logs nothing: the press alone says it was asked."""
    caplog.set_level("INFO")

    def refuse(_argv: list[str], _cwd: Path) -> int:
        raise OSError("no helper")

    monkeypatch.setattr(module, "spawn_detached", refuse)
    with pytest.raises(OSError, match="no helper"):
        launch_relaunch(Settings(data_dir=tmp_path), tmp_path, update=update)
    assert caplog.messages == said


def test_launch_relaunch_starts_this_module(tmp_path, monkeypatch):
    started: list[list[str]] = []
    monkeypatch.setattr(module, "spawn_detached", lambda argv, _cwd: started.append(argv) or 3)
    assert launch_relaunch(Settings(data_dir=tmp_path), tmp_path, update=True) == 3
    assert started[0][1:] == [
        "-m",
        "agent_terminal.relaunch",
        "--checkout",
        str(tmp_path),
        "--app-pid",
        str(os.getpid()),
        "--update",
    ]
    assert parse_args(started[0][3:]).app_pid == os.getpid()


def test_parse_args(tmp_path):
    args = parse_args(["--checkout", str(tmp_path)])
    assert args.checkout == Path(tmp_path)
    assert args.update is False
    assert args.app_pid is None, "an app from before the argument sends none"


@pytest.mark.parametrize(
    ("runs_on", "said"), [(True, RUNS_ON), (False, ENDED), (None, CANNOT_TELL)]
)
def test_main_says_what_became_of_the_closed_app(tmp_path, monkeypatch, caplog, runs_on, said):
    caplog.set_level("INFO")
    monkeypatch.setenv("AGENT_TERMINAL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(module, "spawn_detached", lambda *_: 1)
    monkeypatch.setattr(module, "app_runs_on", {7: runs_on}.__getitem__)
    monkeypatch.setattr(module, "apply_update", lambda *_: UpdateResult(True, "sync"))
    monkeypatch.setattr(module, "in_use", lambda _exe: False)
    monkeypatch.setattr(module, "head_commit", lambda _checkout: "bbb")
    assert main(["--checkout", str(tmp_path), "--update", "--app-pid", "7"]) == 0
    assert caplog.messages[-3:] == [UPDATING, said, "update done: now running bbb"]


def test_main_updates_records_and_starts_the_app(tmp_path, monkeypatch, caplog):
    caplog.set_level("INFO")
    monkeypatch.setenv("AGENT_TERMINAL_DATA_DIR", str(tmp_path))
    started: list[list[str]] = []
    monkeypatch.setattr(module, "spawn_detached", lambda argv, _cwd: started.append(argv) or 1)
    monkeypatch.setattr(
        module,
        "apply_update",
        lambda *_: UpdateResult(True, "uv sync --all-extras", "", 1.0, ("agent-terminal",)),
    )
    heads = iter(["aaa", "bbb"])
    monkeypatch.setattr(module, "head_commit", lambda _checkout: next(heads))
    assert main(["--checkout", str(tmp_path), "--update"]) == 0
    record = json.loads((tmp_path / "update-result.json").read_text(encoding="utf-8"))
    assert record["ok"] is True
    assert record["detail"] == "aaa → bbb"
    assert started[0][1:] == ["-m", "agent_terminal"]
    assert caplog.messages[-3:] == [
        UPDATING,
        REPLACED % "agent-terminal",
        "update done: aaa → bbb",
    ], "`checks/app_updates.py` counts updates by these lines, in this order"


def test_an_update_with_nothing_to_pull_names_the_commit_it_restarted_on():
    assert update_detail("bbb", "bbb") == "now running bbb"


def test_an_update_that_pulled_names_both_commits():
    assert update_detail("aaa", "bbb") == "aaa → bbb"


def test_main_without_update_just_starts_the_app(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TERMINAL_DATA_DIR", str(tmp_path))
    started: list[list[str]] = []
    monkeypatch.setattr(module, "spawn_detached", lambda argv, _cwd: started.append(argv) or 1)
    assert main(["--checkout", str(tmp_path)]) == 0
    assert not (tmp_path / "update-result.json").exists()
    assert len(started) == 1


def test_main_starts_nothing_while_the_app_stays(tmp_path, monkeypatch):
    monkeypatch.setenv("AGENT_TERMINAL_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(module, "wait_for_exit", lambda _lock: False)
    started: list[list[str]] = []
    monkeypatch.setattr(module, "spawn_detached", lambda argv, _cwd: started.append(argv) or 1)
    assert main(["--checkout", str(tmp_path)]) == 1
    assert started == []
