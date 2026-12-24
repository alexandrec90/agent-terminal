import subprocess
import sys
import threading
import time

from agent_terminal import instance
from agent_terminal.instance import (
    acquire_instance_lock,
    end_process_within,
    focus_running_window,
    lock_file,
)

# A closed app with a worker thread still waiting on something, as `gh` can be.
STUCK_AT_EXIT = """
import concurrent.futures, sys, time
from pathlib import Path
from agent_terminal.instance import acquire_instance_lock, end_process_within
held = acquire_instance_lock(Path(sys.argv[1]))
concurrent.futures.ThreadPoolExecutor().submit(time.sleep, float(sys.argv[2]))
end_process_within(float(sys.argv[3]), 7)
"""


def test_a_stuck_thread_does_not_keep_the_process_or_its_lock(tmp_path):
    lock = tmp_path / "app.lock"
    started = time.monotonic()
    done = subprocess.run(
        [sys.executable, "-c", STUCK_AT_EXIT, str(lock), "60", "0.2"], check=False, timeout=50
    )
    assert time.monotonic() - started < 40
    assert done.returncode == 7
    freed = acquire_instance_lock(lock)
    assert freed is not None
    freed.close()


def test_a_process_with_nothing_left_does_not_wait_for_the_grace(tmp_path):
    done = subprocess.run(
        [sys.executable, "-c", STUCK_AT_EXIT, str(tmp_path / "app.lock"), "0", "60"],
        check=False,
        timeout=50,
    )
    assert done.returncode == 0


def test_the_process_is_ended_with_its_exit_code_naming_what_was_busy(caplog):
    caplog.set_level("INFO")
    release = threading.Event()
    stuck = threading.Thread(target=release.wait, name="asyncio_7", daemon=True)
    stuck.start()
    ended = threading.Event()
    codes: list[int] = []

    def end(code: int) -> None:
        codes.append(code)
        ended.set()

    end_process_within(0, 3, end)
    assert ended.wait(10)
    release.set()
    stuck.join()
    assert codes == [3]
    assert "asyncio_7" in caplog.text


def test_the_first_taker_holds_the_lock(tmp_path):
    held = acquire_instance_lock(tmp_path / "app.lock")
    assert held is not None
    held.close()


def test_a_second_taker_is_refused(tmp_path):
    path = tmp_path / "app.lock"
    held = acquire_instance_lock(path)
    assert held is not None
    assert acquire_instance_lock(path) is None
    held.close()


def test_the_lock_is_free_again_once_released(tmp_path):
    path = tmp_path / "app.lock"
    held = acquire_instance_lock(path)
    assert held is not None
    held.close()
    again = acquire_instance_lock(path)
    assert again is not None
    again.close()


def test_creates_the_directory(tmp_path):
    held = acquire_instance_lock(tmp_path / "new" / "app.lock")
    assert held is not None
    held.close()


def test_lock_file_takes_an_open_handle(tmp_path):
    with (tmp_path / "x.lock").open("a+", encoding="utf-8") as handle:
        lock_file(handle)


def test_focus_does_nothing_where_there_is_no_window_to_find(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert focus_running_window() is False
    assert instance.WINDOW_TITLE == "Agent Terminal"
