import os
import subprocess
import sys

import pytest

from agent_terminal import processes
from agent_terminal.processes import (
    TICKS_PER_SECOND,
    ProcessEntry,
    process_created,
    process_parents,
    runs_on,
    started_later,
)


def later(parents: dict[int, int], seconds: dict[int, float], grace: float = 30) -> bool:
    def created(pid: int) -> int | None:
        return int(seconds[pid] * TICKS_PER_SECOND) if pid in seconds else None

    return started_later(1, parents, created, grace)


def test_nothing_under_a_process_is_nothing_later():
    assert not later({1: 0, 9: 8}, {1: 100, 9: 900})


def test_what_started_with_it_is_not_later():
    assert not later({1: 0, 2: 1, 3: 2}, {1: 100, 2: 105, 3: 129})


def test_a_grandchild_started_long_after_is_later():
    assert later({1: 0, 2: 1, 3: 2}, {1: 100, 2: 105, 3: 400})


def test_a_child_older_than_its_parent_belongs_to_another_process():
    assert not later({1: 0, 2: 1, 3: 2}, {1: 100, 2: 50, 3: 400})


def test_a_process_that_has_gone_has_nothing_under_it():
    assert not later({2: 1}, {2: 400})
    assert not later({1: 0, 2: 1}, {1: 100})


def test_a_loop_of_parents_ends():
    assert not later({1: 2, 2: 1}, {1: 100, 2: 100})


def test_elsewhere_than_windows_nothing_is_known(monkeypatch):
    monkeypatch.setattr(processes.sys, "platform", "linux")
    assert process_parents() is None
    assert process_created(os.getpid()) is None
    assert runs_on(os.getpid(), 0) is None


class FakeKernel:
    """`kernel32` for `runs_on`: the handle it opens, and what the wait on it returns."""

    def __init__(self, handle: int, waited: int) -> None:
        self.OpenProcess = lambda *_: handle
        self.WaitForSingleObject = lambda *_: waited
        self.closed: list[int] = []
        self.CloseHandle = lambda opened: self.closed.append(opened)


@pytest.mark.parametrize(
    ("handle", "error", "waited", "expected"),
    [
        (5, 0, processes.WAIT_ENDED, False),
        (5, 0, processes.WAIT_TIMEOUT, True),
        (5, 0, 0xFFFFFFFF, None),  # the wait itself failed
        (0, processes.NO_SUCH_PROCESS, 0, False),
        (0, 5, 0, None),  # access denied
    ],
)
def test_only_a_process_seen_to_end_has_ended(monkeypatch, handle, error, waited, expected):
    kernel = FakeKernel(handle, waited)
    monkeypatch.setattr(processes.sys, "platform", "win32")
    monkeypatch.setattr(processes.ctypes, "WinDLL", lambda *_, **__: kernel, raising=False)
    monkeypatch.setattr(processes.ctypes, "get_last_error", lambda: error, raising=False)
    assert runs_on(7, 0) is expected
    assert kernel.closed == ([handle] if handle else [])


@pytest.mark.ci_e2e  # Windows' own wait on a process
def test_a_real_process_runs_on_until_it_ends():
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        assert runs_on(child.pid, 0.1)
    finally:
        child.communicate(b"\n")
    # `child` still holds a handle to it, so Windows still knows the number.
    assert process_created(child.pid) is not None
    assert runs_on(child.pid, 5) is False


def test_the_entry_has_room_for_a_path():
    assert ProcessEntry.szExeFile.size >= 260


@pytest.mark.ci_e2e  # Windows' process snapshot; any Windows runner has one
def test_a_real_child_is_found_with_its_start_time():
    child = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)
    try:
        parents = process_parents()
        assert parents is not None
        assert parents[child.pid] == os.getpid()
        own, its = process_created(os.getpid()), process_created(child.pid)
        assert own is not None
        assert its is not None
        assert own < its
        assert started_later(os.getpid(), parents, process_created, 0)
    finally:
        child.communicate(b"\n")
