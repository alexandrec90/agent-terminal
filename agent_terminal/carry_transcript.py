"""A Claude transcript as parts that are written once, so a long session sends only what it
has gained since the last time.

Claude appends to a transcript, one JSON record a line. Each part is the stretch since the
part before, gzipped, and carries the hash of the whole transcript up to its end. That
hash says whether a transcript on disk is an earlier state of a stored one, a later one,
or neither. Blocking.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import os
import shutil
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

BLOCK = 1024 * 1024
# Past this many, the transcript is stored afresh as one part.
MAX_PARTS = 60


@dataclass(frozen=True)
class Part:
    """`blob` holds the transcript from the last part's end to `end`; `sha` is of all of
    it from the start to `end`."""

    blob: str
    end: int
    sha: str


def settled_size(path: Path) -> int:
    """How much of the file is whole lines: Claude may be partway through the last."""
    with path.open("rb") as handle:
        at = handle.seek(0, os.SEEK_END)
        while at > 0:
            start = max(at - BLOCK, 0)
            handle.seek(start)
            newline = handle.read(at - start).rfind(b"\n")
            if newline >= 0:
                return start + newline + 1
            at = start
    return 0


def hashes_at(path: Path, ends: Iterable[int]) -> dict[int, str]:
    """The hash of the file's first `end` bytes, for each end the file reaches."""
    found: dict[int, str] = {}
    digest = hashlib.sha256()
    at = 0
    with path.open("rb") as handle:
        for end in sorted(set(ends)):
            while at < end:
                block = handle.read(min(BLOCK, end - at))
                if not block:
                    return found
                digest.update(block)
                at += len(block)
            found[end] = digest.hexdigest()
    return found


def has_turns(path: Path, start: int, end: int) -> bool:
    """Whether anything was said between two offsets. Claude also writes there when a
    session is only opened or closed (its mode, its title), which is no reason to take a
    session as having gone on."""
    with path.open("rb") as handle:
        handle.seek(start)
        while handle.tell() < end and (line := handle.readline()):
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("type") in ("user", "assistant"):
                return True
    return False


def next_part(
    path: Path, parts: tuple[Part, ...], folder: str, scratch: Path
) -> tuple[tuple[Part, ...], Path | None]:
    """The parts that hold the transcript as it is now, and the file to store as the last
    of them. The same parts and None if it has gained nothing. `folder` is where its blobs
    go."""
    size = settled_size(path)
    last = parts[-1] if parts else None
    hashes = hashes_at(path, [size, *([last.end] if last else [])])
    if last is not None and last.end == size and hashes[size] == last.sha:
        return parts, None
    appended = last is not None and last.end < size and hashes.get(last.end) == last.sha
    if appended and last is not None and not has_turns(path, last.end, size):
        return parts, None
    kept = parts if appended and len(parts) < MAX_PARTS else ()
    start = kept[-1].end if kept else 0
    packed = scratch / "part.gz"
    _pack(path, start, size, packed)
    name = f"{folder}/{start}-{hashes[size][:16]}.gz"
    return (*kept, Part(name, size, hashes[size])), packed


def _pack(path: Path, start: int, end: int, target: Path) -> None:
    with path.open("rb") as source, gzip.open(target, "wb", compresslevel=6) as packed:
        source.seek(start)
        left = end - start
        while left > 0:
            block = source.read(min(BLOCK, left))
            if not block:
                raise OSError(f"{path} shrank while it was read")
            packed.write(block)
            left -= len(block)


def is_saved(path: Path, parts: Iterable[Part]) -> bool:
    """Whether everything said in the file is in one of these saved states of it."""
    states = {part.end: part.sha for part in parts}
    hashes = hashes_at(path, states)
    ends = [end for end, sha in states.items() if hashes.get(end) == sha]
    return bool(ends) and not has_turns(path, max(ends), settled_size(path))


def held_parts(path: Path, parts: tuple[Part, ...]) -> int:
    """How many of the parts, from the first, the file on disk begins with."""
    hashes = hashes_at(path, [part.end for part in parts])
    held = 0
    for part in parts:
        if hashes.get(part.end) != part.sha:
            break
        held += 1
    return held


def assemble(
    start: Path | None, held: int, parts: tuple[Part, ...], packed: list[Path], target: Path
) -> None:
    """Write the whole transcript to `target`: the first `held` parts from `start`, the
    rest from their files. Raises `ValueError` if it is not what was stored."""
    with target.open("wb") as whole:
        if start is not None and held:
            left = parts[held - 1].end
            with start.open("rb") as source:
                while left > 0 and (block := source.read(min(BLOCK, left))):
                    whole.write(block)
                    left -= len(block)
        for file in packed:
            with gzip.open(file, "rb") as source:
                shutil.copyfileobj(source, whole, BLOCK)
    end = parts[-1].end
    if target.stat().st_size != end or hashes_at(target, [end]).get(end) != parts[-1].sha:
        raise ValueError("the stored conversation is damaged")


def rewrite(source: Path, target: Path, changes: dict[str, str]) -> None:
    """Copy a transcript with some text changed throughout: its session's id and folder,
    for a copy that is a session of its own."""
    pairs = [(old.encode(), new.encode()) for old, new in changes.items()]
    with source.open("rb") as lines, target.open("wb") as out:
        for line in lines:
            for old, new in pairs:
                line = line.replace(old, new)
            out.write(line)
