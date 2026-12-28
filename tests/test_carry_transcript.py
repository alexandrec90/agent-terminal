"""A transcript stored as the parts it grew by (`carry_transcript.py`)."""

import hashlib
import json
from pathlib import Path

import pytest

from agent_terminal import carry_transcript as module
from agent_terminal.carry_transcript import (
    Part,
    assemble,
    has_turns,
    hashes_at,
    held_parts,
    is_saved,
    next_part,
    rewrite,
    settled_size,
)


def said(text: str) -> bytes:
    return json.dumps({"type": "user", "message": {"content": text}}).encode() + b"\n"


HOUSEKEEPING = b'{"type":"mode","mode":"normal"}\n'


def store(path: Path, parts, scratch: Path, stored: dict[str, bytes]):
    """Save the transcript as it is now, as the store would keep it."""
    parts, packed = next_part(path, parts, "blobs/m/s", scratch)
    if packed is not None:
        stored[parts[-1].blob] = packed.read_bytes()
    return parts


def unpack(parts, stored, scratch: Path) -> list[Path]:
    files = []
    for number, part in enumerate(parts):
        file = scratch / f"{number}.in"
        file.write_bytes(stored[part.blob])
        files.append(file)
    return files


def test_only_whole_lines_count(tmp_path, monkeypatch):
    path = tmp_path / "t"
    path.write_bytes(b"one\ntwo\nthr")
    assert settled_size(path) == 8
    monkeypatch.setattr(module, "BLOCK", 2)
    assert settled_size(path) == 8
    path.write_bytes(b"no line yet")
    assert settled_size(path) == 0


def test_a_grown_transcript_sends_only_what_it_gained(tmp_path):
    path, stored = tmp_path / "t.jsonl", {}
    path.write_bytes(said("one"))
    first = store(path, (), tmp_path, stored)
    assert store(path, first, tmp_path, stored) is first
    with path.open("ab") as handle:
        handle.write(said("two") + b'{"type":"us')
    second = store(path, first, tmp_path, stored)
    assert second[:1] == first and len(second) == len(stored) == 2
    whole = tmp_path / "whole"
    assemble(None, 0, second, unpack(second, stored, tmp_path), whole)
    assert whole.read_bytes() == said("one") + said("two")


def test_an_opened_session_that_said_nothing_has_not_gone_on(tmp_path):
    path, stored = tmp_path / "t.jsonl", {}
    path.write_bytes(said("one"))
    parts = store(path, (), tmp_path, stored)
    with path.open("ab") as handle:
        handle.write(HOUSEKEEPING + b"not json\n")
    assert store(path, parts, tmp_path, stored) is parts
    assert is_saved(path, parts)
    assert not has_turns(path, parts[-1].end, settled_size(path))
    with path.open("ab") as handle:
        handle.write(said("two"))
    assert not is_saved(path, parts)
    assert len(store(path, parts, tmp_path, stored)) == 2


def test_a_rewritten_transcript_is_stored_afresh(tmp_path):
    path, stored = tmp_path / "t.jsonl", {}
    path.write_bytes(said("one"))
    parts = store(path, (), tmp_path, stored)
    path.write_bytes(said("other") + said("two"))
    again = store(path, parts, tmp_path, stored)
    assert len(again) == 1 and again != parts
    assert not is_saved(path, parts)


def test_many_parts_become_one(tmp_path, monkeypatch):
    monkeypatch.setattr(module, "MAX_PARTS", 2)
    path, stored, parts = tmp_path / "t.jsonl", {}, ()
    counts = []
    for number in range(4):
        with path.open("ab") as handle:
            handle.write(said(str(number)))
        parts = store(path, parts, tmp_path, stored)
        counts.append(len(parts))
    assert counts == [1, 2, 1, 2]


def test_a_transcript_here_needs_only_the_parts_it_lacks(tmp_path):
    path, stored = tmp_path / "t.jsonl", {}
    path.write_bytes(said("one"))
    parts = store(path, (), tmp_path, stored)
    here = tmp_path / "here"
    here.write_bytes(path.read_bytes() + HOUSEKEEPING)
    with path.open("ab") as handle:
        handle.write(said("two"))
    parts = store(path, parts, tmp_path, stored)
    assert held_parts(here, parts) == 1
    whole = tmp_path / "whole"
    assemble(here, 1, parts, unpack(parts[1:], stored, tmp_path), whole)
    assert whole.read_bytes() == path.read_bytes()


def test_a_part_ends_at_the_hash_of_all_before_it(tmp_path):
    path = tmp_path / "t.jsonl"
    path.write_bytes(said("one") + said("two"))
    end = len(said("one"))
    found = hashes_at(path, [end, 2 * end])
    assert found[end] == hashlib.sha256(said("one")).hexdigest()
    assert is_saved(path, [Part("b", 2 * end, found[2 * end])])


def test_a_damaged_part_is_refused(tmp_path):
    path, stored = tmp_path / "t.jsonl", {}
    path.write_bytes(said("one"))
    parts = store(path, (), tmp_path, stored)
    path.write_bytes(said("two"))
    store(path, (), tmp_path, stored)
    wrong = [blob for name, blob in stored.items() if name != parts[0].blob]
    (tmp_path / "bad").write_bytes(wrong[0])
    with pytest.raises(ValueError, match="damaged"):
        assemble(None, 0, parts, [tmp_path / "bad"], tmp_path / "whole")


def test_rewrite_changes_every_mention(tmp_path):
    source, target = tmp_path / "a", tmp_path / "b"
    source.write_bytes(b'{"id":"old","cwd":"C:\\\\x"}\n{"id":"old"}\n')
    rewrite(source, target, {"old": "new", "C:\\\\x": "C:\\\\y"})
    assert target.read_bytes() == b'{"id":"new","cwd":"C:\\\\y"}\n{"id":"new"}\n'
