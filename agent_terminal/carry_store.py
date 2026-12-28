"""The place the user's PCs leave their sessions for each other: a folder on one that is
always on, reached over SFTP, or a plain folder.

SFTP rather than commands over SSH, as a PC's SSH shell may be `cmd` or PowerShell and
the two agree on nothing. The layout, under `ROOT`:

    machines/<machine>.json              one PC's open tabs, written by that PC alone
    blobs/<machine>/<session>/<name>     what those tabs hold, written once, by that PC

So no two PCs ever write one file, and nothing needs a lock. Blocking.
"""

from __future__ import annotations

import re
import shutil
import socket
import subprocess
import tempfile
from collections.abc import Iterable, Mapping
from pathlib import Path, PurePosixPath
from typing import Protocol

from agent_terminal.gitinfo import NO_WINDOW

ROOT = ".agent-terminal-sync"
CONNECT_SECONDS = 10
# A first upload can hold a session of a hundred megabytes, over a cafe's network.
TRANSFER_SECONDS = 900
MACHINES = "machines"
BLOBS = "blobs"
# A name as `~/.ssh/config` or DNS has it, never one `sftp` would read as an option.
HOST = re.compile(r"[A-Za-z0-9][A-Za-z0-9._@-]*")
BLOB_PATH = re.compile(r"blobs(/[A-Za-z0-9_-][A-Za-z0-9._-]*){3}")


class StoreError(Exception):
    """The other PC could not be reached, or refused. The text is fit to show the user."""


class Store(Protocol):
    """Paths are relative to the store's root, with `/`."""

    def put(self, files: Mapping[str, Path]) -> None: ...
    def get(self, files: Mapping[str, Path]) -> None: ...
    def indexes(self) -> dict[str, bytes]: ...
    def blobs(self, machine: str) -> list[str]: ...
    def delete(self, paths: Iterable[str]) -> None: ...


class FolderStore:
    """A folder this PC can open: the store on the PC that keeps it, or a network drive."""

    def __init__(self, root: Path) -> None:
        self._root = root

    def put(self, files: Mapping[str, Path]) -> None:
        """Copy local files in, each appearing whole or not at all."""
        try:
            for name, source in files.items():
                target = self._root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                part = target.with_name(target.name + ".part")
                shutil.copyfile(source, part)
                part.replace(target)
        except OSError as exc:
            raise StoreError(str(exc)) from exc

    def get(self, files: Mapping[str, Path]) -> None:
        """Copy stored files out."""
        try:
            for name, target in files.items():
                shutil.copyfile(self._root / name, target)
        except OSError as exc:
            raise StoreError(str(exc)) from exc

    def indexes(self) -> dict[str, bytes]:
        """Every PC's index, by the PC's name."""
        try:
            found = (self._root / MACHINES).glob("*.json")
            return {path.stem: path.read_bytes() for path in found}
        except OSError as exc:
            raise StoreError(str(exc)) from exc

    def blobs(self, machine: str) -> list[str]:
        """Every blob one PC has left."""
        found = (self._root / BLOBS / machine).glob("*/*")
        return sorted(path.relative_to(self._root).as_posix() for path in found)

    def delete(self, paths: Iterable[str]) -> None:
        """Remove blobs, one already gone included."""
        try:
            for name in paths:
                (self._root / name).unlink(missing_ok=True)
        except OSError as exc:
            raise StoreError(str(exc)) from exc


def _quoted(path: str | PurePosixPath | Path) -> str:
    text = path.as_posix() if isinstance(path, Path) else str(path)
    if '"' in text or "\n" in text:
        raise StoreError(f"not a path to copy: {text!r}")
    return f'"{text}"'


def _parents(names: Iterable[str]) -> list[str]:
    """Every folder the names sit in under the root, outermost first."""
    found: dict[str, None] = {ROOT: None}
    for name in names:
        for parent in reversed((PurePosixPath(ROOT) / name).parents):
            if str(parent) != ".":
                found[str(parent)] = None
    return list(found)


class SftpStore:
    """The store in the home folder of the login `host` names, by the user's own SSH
    configuration and keys. Never asks for a password: one it needs is a failure."""

    def __init__(self, host: str, command: str = "sftp") -> None:
        if not HOST.fullmatch(host):
            raise ValueError(f"not an SSH host: {host!r}")
        self._host = host
        self._command = command

    def _run(self, lines: list[str]) -> list[str]:
        """Run SFTP commands, stopping at the first to fail unless it begins with `-`.
        Returns what they printed, without the commands themselves."""
        options = ("-o", "BatchMode=yes", "-o", f"ConnectTimeout={CONNECT_SECONDS}")
        try:
            done = subprocess.run(  # noqa: S603 - a fixed command, and a host checked above
                [self._command, "-q", *options, "-b", "-", self._host],
                input="\n".join(lines) + "\n",
                capture_output=True,
                encoding="utf-8",
                errors="replace",
                timeout=TRANSFER_SECONDS,
                creationflags=NO_WINDOW,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise StoreError(f"{self._host}: {exc}") from exc
        if done.returncode != 0:
            # OpenSSH opens with warnings of its own, marked `**`; the reason comes last.
            said = [line for line in done.stderr.splitlines() if line and line[:2] != "**"]
            raise StoreError(f"{self._host}: {said[-1] if said else 'sftp failed'}")
        return [line for line in done.stdout.splitlines() if not line.startswith("sftp>")]

    def put(self, files: Mapping[str, Path]) -> None:
        """Copy local files in, each appearing whole or not at all."""
        lines = [f"-mkdir {_quoted(folder)}" for folder in _parents(files)]
        for name, source in files.items():
            target = f"{ROOT}/{name}"
            lines.append(f"put {_quoted(source)} {_quoted(target + '.part')}")
            lines.append(f"rename {_quoted(target + '.part')} {_quoted(target)}")
        self._run(lines)

    def get(self, files: Mapping[str, Path]) -> None:
        """Copy stored files out."""
        self._run([f"get {_quoted(f'{ROOT}/{n}')} {_quoted(to)}" for n, to in files.items()])

    def indexes(self) -> dict[str, bytes]:
        """Every PC's index, by the PC's name. All of them or `StoreError`: one missing
        would read as a PC with no tabs."""
        folder = f"{ROOT}/{MACHINES}"
        with tempfile.TemporaryDirectory(prefix="agent-terminal-") as scratch:
            # Failures pass, as before any PC has saved there is nothing to list.
            printed = self._run(
                [f"-ls -1 {folder}", f"-get {folder}/*.json {_quoted(Path(scratch))}"]
            )
            names = {PurePosixPath(line.strip()).name for line in printed}
            listed = {name for name in names if name.endswith(".json")}
            found = {path.name: path.read_bytes() for path in Path(scratch).glob("*.json")}
        if not listed <= set(found):
            raise StoreError(f"{self._host}: could not read every PC's tabs")
        return {name.removesuffix(".json"): body for name, body in found.items()}

    def blobs(self, machine: str) -> list[str]:
        """Every blob one PC has left."""
        printed = self._run([f"-ls -1 {ROOT}/{BLOBS}/{machine}/*/*"])
        names = (line.strip().removeprefix(f"{ROOT}/") for line in printed)
        return sorted(name for name in names if BLOB_PATH.fullmatch(name))

    def delete(self, paths: Iterable[str]) -> None:
        """Remove blobs, one already gone included."""
        lines = [f"-rm {_quoted(f'{ROOT}/{name}')}" for name in paths]
        if lines:
            self._run(lines)


def this_machine() -> str:
    """This PC's name, as its files in the store carry it."""
    return re.sub(r"[^A-Za-z0-9_-]", "-", socket.gethostname()) or "unnamed"


def open_store(where: str, machine: str | None = None) -> Store | None:
    """The store `where` names: a folder by its path, else an SSH host. None for no name.
    The PC that keeps the store opens it as a folder, needing no SSH to itself."""
    if not where:
        return None
    if "/" in where or "\\" in where:
        return FolderStore(Path(where))
    if where.casefold() == (machine or this_machine()).casefold():
        return FolderStore(Path.home() / ROOT)
    return SftpStore(where)
