import base64
import sys

import pytest

from agent_terminal.elevate import powershell_arguments, run_elevated


def test_the_script_travels_encoded():
    script = "Write-Output 'a \"b\"'"
    *flags, encoded = powershell_arguments(script).split(" ")
    assert flags == ["-NoProfile", "-NonInteractive", "-EncodedCommand"]
    assert base64.b64decode(encoded).decode("utf-16-le") == script


def test_nowhere_but_windows(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    with pytest.raises(OSError, match="only Windows"):
        run_elevated("exit 0")


@pytest.mark.ci_e2e  # the real ShellExecuteExW; "open" is "runas" without the prompt
def test_the_scripts_exit_code_comes_back():
    assert run_elevated("exit 7", verb="open") == 7
