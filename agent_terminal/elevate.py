"""Runs a PowerShell script as administrator, which Windows asks the user about first.

`ShellExecuteExW` from this process, rather than `Start-Process -Verb RunAs` from a hidden
one: Windows brings the prompt to the front only for the program the user is in.
"""

from __future__ import annotations

import base64
import os
import sys
from pathlib import Path

SEE_MASK_NOCLOSEPROCESS = 0x40
SEE_MASK_NOASYNC = 0x100
SW_HIDE = 0
ERROR_CANCELLED = 1223
INFINITE = 0xFFFFFFFF


class DeclinedError(Exception):
    """The user said no to Windows' prompt, or left it until it gave up."""


def powershell_arguments(script: str) -> str:
    """Base64, so nothing on the way can read the script's quotes as its own."""
    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    return f"-NoProfile -NonInteractive -EncodedCommand {encoded}"


def run_elevated(script: str, verb: str = "runas") -> int:
    """The script's exit code. Blocking, on the user too. Raises `DeclinedError`, or
    `OSError` when it could not be started."""
    if sys.platform != "win32":
        raise OSError("only Windows can run a script as administrator")
    import ctypes
    from ctypes import wintypes

    class ExecuteInfo(ctypes.Structure):
        """SHELLEXECUTEINFOW."""

        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("fMask", wintypes.ULONG),
            ("hwnd", wintypes.HWND),
            ("lpVerb", wintypes.LPCWSTR),
            ("lpFile", wintypes.LPCWSTR),
            ("lpParameters", wintypes.LPCWSTR),
            ("lpDirectory", wintypes.LPCWSTR),
            ("nShow", ctypes.c_int),
            ("hInstApp", wintypes.HINSTANCE),
            ("lpIDList", ctypes.c_void_p),
            ("lpClass", wintypes.LPCWSTR),
            ("hkeyClass", wintypes.HKEY),
            ("dwHotKey", wintypes.DWORD),
            ("hIcon", wintypes.HANDLE),
            ("hProcess", wintypes.HANDLE),
        ]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(ExecuteInfo)]
    shell32.ShellExecuteExW.restype = wintypes.BOOL
    kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    system = Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32"
    info = ExecuteInfo()
    info.cbSize = ctypes.sizeof(info)
    info.fMask = SEE_MASK_NOCLOSEPROCESS | SEE_MASK_NOASYNC
    info.lpVerb = verb
    info.lpFile = str(system / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    info.lpParameters = powershell_arguments(script)
    info.lpDirectory = str(system)
    info.nShow = SW_HIDE
    if not shell32.ShellExecuteExW(ctypes.byref(info)):
        error = ctypes.get_last_error()
        if error == ERROR_CANCELLED:
            raise DeclinedError
        raise ctypes.WinError(error)
    try:
        kernel32.WaitForSingleObject(info.hProcess, INFINITE)
        code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(info.hProcess, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        return code.value
    finally:
        kernel32.CloseHandle(info.hProcess)
