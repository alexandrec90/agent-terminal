"""A session taken from one of the user's PCs to another: its conversation, its worktree and
the uncommitted files in it, saved where every PC can reach them (`carry_store.py`).

Each save of a session has a version and names every version it came from. So a PC can
tell a session that simply went on elsewhere, which it may take up, from one that went on
in two places, which it may not: taking either would lose the other. Then the other PC's
is opened as a separate session, in a worktree of its own.

All the PCs have the projects at the same paths, which is what lets Claude find a
conversation filed under its folder's path. Everything here blocks: git, disk and network.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
import time
import uuid
import zipfile
from collections.abc import Iterable
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Any

from agent_terminal import agents, carry_transcript, carry_work, gitinfo
from agent_terminal.carry_store import BLOB_PATH, BLOBS, Store
from agent_terminal.carry_transcript import Part
from agent_terminal.carry_work import Diverged, Work
from agent_terminal.prompts import claude_transcript_dir
from agent_terminal.settings import Settings
from agent_terminal.store import Tab, tab_from_dict

SCHEMA = 1
PLAIN_NAME = re.compile(r"[A-Za-z0-9-]+")
# What of a tab's record another PC needs. Its id, sleep and flags are each PC's own.
TAB_FIELDS = (
    "project",
    "project_path",
    "agent",
    "created_at",
    "worktree",
    "cwd",
    "title",
    "updated_at",
    "local_client",
    "mid_turn",
)
MAX_ANCESTRY = 300

SAME = "same"
AHEAD = "ahead"
BEHIND = "behind"
DIVERGED = "diverged"


class CarryError(Exception):
    """A session cannot be saved or taken up. The text is fit to show the user."""


@dataclass(frozen=True)
class Entry:
    """One saved state of a session."""

    session_id: str
    version: str
    ancestry: tuple[str, ...]
    machine: str
    saved_at: float
    tab: dict[str, Any]
    # Claude's name for the folder the transcript is filed under.
    slug: str
    parts: tuple[Part, ...]
    # The session's own folder beside its transcript, zipped: subagents, long results.
    side: str | None = None
    work: Work | None = None
    bundle: str | None = None
    # Uncommitted files in a main checkout, which is not carried: other tabs share it.
    left_behind: int = 0
    # Its tab was closed on that PC, and it is kept for a PC that is behind it.
    closed: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def commit(self) -> str | None:
        """The commit holding its worktree's work, on the PC that saved it."""
        return self.work.commit if self.work else None

    def blobs(self) -> set[str]:
        named = {part.blob for part in self.parts} | {self.side, self.bundle}
        return {name for name in named if name}


@dataclass(frozen=True)
class Known:
    """What this PC last saved or took of a session, and what its worktree held then."""

    entry: Entry
    commit: str | None = None


def _plain(value: object) -> str:
    if not isinstance(value, str) or not PLAIN_NAME.fullmatch(value):
        raise ValueError(f"not a plain name: {value!r}")
    return value


def _blob(value: object) -> str:
    if not isinstance(value, str) or not BLOB_PATH.fullmatch(value) or ".." in value:
        raise ValueError(f"not a blob: {value!r}")
    return value


def _work_from(data: dict[str, Any] | None) -> Work | None:
    if data is None:
        return None
    for commit in (data["head"], data["commit"]):
        if not gitinfo.COMMIT_HASH.fullmatch(commit):
            raise ValueError(f"not a commit: {commit!r}")
    branch = data["branch"]
    if branch is not None and (not isinstance(branch, str) or branch.startswith("-")):
        raise ValueError(f"not a branch: {branch!r}")
    return Work(branch, data["head"], data["commit"])


def entry_from_dict(data: dict[str, Any]) -> Entry:
    """Read one back. Raises `ValueError`, since names in it become paths and arguments."""
    try:
        parts = tuple(Part(_blob(p["blob"]), int(p["end"]), str(p["sha"])) for p in data["parts"])
        if not parts:
            raise ValueError("no conversation")
        tab = {key: data["tab"].get(key) for key in TAB_FIELDS}
        tab_from_dict({"id": "", **tab})
        return Entry(
            session_id=_plain(data["session_id"]),
            version=_plain(data["version"]),
            ancestry=tuple(_plain(item) for item in data["ancestry"]),
            machine=str(data["machine"]),
            saved_at=float(data["saved_at"]),
            tab=tab,
            slug=_plain(data["slug"]),
            parts=parts,
            side=_blob(data["side"]) if data.get("side") else None,
            work=_work_from(data.get("work")),
            bundle=_blob(data["bundle"]) if data.get("bundle") else None,
            left_behind=int(data.get("left_behind", 0)),
            closed=bool(data.get("closed", False)),
        )
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError(f"malformed session: {exc!r}") from exc


def index_text(
    machine: str, entries: Iterable[Entry], working: Iterable[str], closing: Iterable[str] = ()
) -> str:
    """One PC's file in the store. `working` names the sessions mid-turn there, `closing`
    the states whose tabs it asks the other PCs to close."""
    body = {
        "schema": SCHEMA,
        "machine": machine,
        "entries": [entry.to_dict() for entry in entries],
        "working": sorted(working),
        "closing": sorted(closing),
    }
    return json.dumps(body, sort_keys=True)


def parse_index(body: bytes) -> tuple[list[Entry], set[str]]:
    """A PC's sessions, and those mid-turn. Raises `ValueError`."""
    data = json.loads(body)
    if not isinstance(data, dict) or data.get("schema") != SCHEMA:
        raise ValueError("written by another version of the app")
    return [entry_from_dict(item) for item in data["entries"]], set(data.get("working", []))


def parse_closing(body: bytes) -> set[str]:
    """What an index `parse_index` could read asks to have closed: nothing, from a version
    of the app that could not ask."""
    asked = json.loads(body).get("closing", [])
    return {item for item in asked if isinstance(item, str)} if isinstance(asked, list) else set()


def relation(mine: Entry, other: Entry) -> str:
    """Where `other` stands to `mine`."""
    if mine.version == other.version:
        return SAME
    if mine.version in other.ancestry:
        return AHEAD
    return BEHIND if other.version in mine.ancestry else DIVERGED


def descended(entry: Entry, *others: Entry) -> tuple[str, ...]:
    """The ancestry of a version that follows `entry`, and accounts for `others` too."""
    seen: dict[str, None] = {}
    for one in (*others, entry):
        for version in (*one.ancestry, one.version):
            seen.pop(version, None)
            seen[version] = None
    return tuple(seen)[-MAX_ANCESTRY:]


def can_carry(tab: Tab) -> bool:
    """Whether the tab's session can be carried: Claude Code's, which resumes by id."""
    return agents.speaks_claude(tab) and bool(tab.session_id)


def short_name(machine: str) -> str:
    """A PC's name without what Windows puts before every one it makes up."""
    return machine.removeprefix("DESKTOP-").removeprefix("LAPTOP-")


def is_paused(entry: Entry) -> bool:
    """Whether the app closed there in the middle of its turn, for the next PC to carry on
    with. Not once its tab was closed: the user was done with it."""
    return bool(entry.tab.get("mid_turn")) and not entry.closed


def tab_for(entry: Entry) -> Tab:
    """A new tab on this PC for a session taken up here."""
    known = {**entry.tab, "mid_turn": is_paused(entry)}
    return tab_from_dict({"id": uuid.uuid4().hex, "session_id": entry.session_id, **known})


def _side_folder(transcript: Path) -> Path:
    return transcript.with_suffix("")


def _zip_side(folder: Path, target: Path) -> str | None:
    """Pack a session's own folder, returning a hash of what is in it. None if empty."""
    files = sorted(path for path in folder.rglob("*") if path.is_file())
    if not files:
        return None
    digest = hashlib.sha256()
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as packed:
        for path in files:
            name = path.relative_to(folder).as_posix()
            content = path.read_bytes()
            digest.update(f"{name}\0{len(content)}\0".encode())
            digest.update(content)
            packed.writestr(name, content)
    return digest.hexdigest()[:16]


def _uncommitted(tree: Path) -> int:
    if not tree.is_dir() or gitinfo.git_dir(tree) is None:
        return 0
    return len(gitinfo.run_git(tree, "status", "--porcelain").splitlines())


def _settle(entry: Entry, known: Known | None) -> Known:
    """`entry` as this PC's new state of the session, or `known`'s version with the tab's
    new description if nothing in it changed."""
    commit = entry.commit()
    if known is None:
        return Known(entry, commit)
    last = known.entry
    if commit is not None and commit == last.commit():
        # What this PC's tree held then: line endings can make the same work another
        # commit here than on the PC that saved it.
        commit = known.commit
    if (entry.parts, entry.side, commit) != (last.parts, last.side, known.commit):
        return Known(entry, commit)
    same = replace(last, tab=entry.tab, work=entry.work, left_behind=entry.left_behind)
    return Known(same, commit)


class Packing:
    """What a session gained since `known`, as files to store: `uploads`, by the name each
    is stored under. What `known` already stored is named again, not packed again."""

    def __init__(self, known: Known | None, folder: str, scratch: Path) -> None:
        self._known = known
        self._folder = folder
        self._scratch = scratch
        self.uploads: dict[str, Path] = {}

    def transcript(self, path: Path) -> tuple[Part, ...]:
        """The conversation's parts. None of them if not a line of it is whole yet."""
        last = self._known.entry.parts if self._known else ()
        parts, packed = carry_transcript.next_part(path, last, self._folder, self._scratch)
        if parts[-1].end == 0:
            return ()
        if packed is not None:
            self.uploads[parts[-1].blob] = packed
        return parts

    def side(self, folder: Path) -> str | None:
        """The session's own folder beside its transcript."""
        packed = self._scratch / "side.zip"
        digest = _zip_side(folder, packed)
        if digest is None:
            return None
        name = f"side-{digest}.zip"
        last = self._known.entry.side if self._known else None
        if last is not None and last.endswith(f"/{name}"):
            return last
        self.uploads[f"{self._folder}/{name}"] = packed
        return f"{self._folder}/{name}"

    def work(self, tree: Path, session_id: str) -> tuple[Work | None, str | None]:
        """The worktree's work and its bundle. None for a tab in no worktree of its own:
        moving a main checkout on another PC would move it under every tab there. A
        worktree removed since is as it was last saved: its removal is not work."""
        last = self._known.entry if self._known else None
        if not gitinfo.folder_stands(tree):
            return (last.work, last.bundle) if last else (None, None)
        if gitinfo.main_checkout(tree) is None or gitinfo.in_main_checkout(tree):
            return None, None
        work = carry_work.capture(tree)
        if self._known and last and last.work and self._known.commit == work.commit:
            return replace(last.work, branch=work.branch), last.bundle
        packed = self._scratch / "work.bundle"
        if not carry_work.bundle(tree, session_id, work, packed):
            return work, None
        name = f"{self._folder}/work-{work.commit[:16]}.bundle"
        self.uploads[name] = packed
        return work, name


class Carrier:
    """Saves this PC's sessions to the store, and takes up those of others."""

    def __init__(self, settings: Settings, store: Store, machine: str) -> None:
        self._home = settings.claude_home
        self._store = store
        self._machine = machine

    # --- saving ---

    def save(self, tab: Tab, known: Known | None) -> Known | None:
        """Store what the session has gained since `known`, returning what is stored now:
        `known`'s own version if it gained nothing. None for a session with nothing said
        in it yet. Raises `StoreError`, `GitError` or `OSError`."""
        session_id = tab.session_id
        transcript = agents.claude_transcript(self._home, session_id) if session_id else None
        if session_id is None or transcript is None:
            return None
        folder = f"{BLOBS}/{self._machine}/{session_id}"
        with tempfile.TemporaryDirectory(prefix="agent-terminal-") as temporary:
            packing = Packing(known, folder, Path(temporary))
            parts = packing.transcript(transcript)
            if not parts:
                return None
            tree = agents.tab_tree(tab)
            work, bundle = packing.work(tree, session_id)
            entry = Entry(
                session_id=session_id,
                version=uuid.uuid4().hex,
                ancestry=descended(known.entry) if known else (),
                machine=self._machine,
                saved_at=time.time(),
                tab={key: value for key, value in tab.to_dict().items() if key in TAB_FIELDS},
                slug=transcript.parent.name,
                parts=parts,
                side=packing.side(_side_folder(transcript)),
                work=work,
                bundle=bundle,
                left_behind=0 if work else _uncommitted(tree),
            )
            if packing.uploads:
                self._store.put(packing.uploads)
        return _settle(entry, known)

    # --- taking up ---

    def take(self, entry: Entry, known: Known | None) -> tuple[Known, bool]:
        """Put a session here as it was saved, and say whether its worktree was cut.
        Raises `Diverged`, with nothing changed, if this PC has anything of its own in it."""
        self._need_project(entry)
        here = agents.claude_transcript(self._home, entry.session_id)
        held = self._own_transcript(here, entry, known)
        with tempfile.TemporaryDirectory(prefix="agent-terminal-") as temporary:
            scratch = Path(temporary)
            whole = self._fetch_transcript(entry, here, held, scratch)
            commit, cut = None, False
            if entry.work is not None:
                self._fetch_work(entry, scratch)
                tree = Path(entry.tab["cwd"])
                last = known.commit if known else None
                repository = self._repository(entry)
                cut = carry_work.restore(repository, tree, entry.session_id, entry.work, last)
                commit = carry_work.capture(tree).commit
            target = self._home / "projects" / entry.slug / f"{entry.session_id}.jsonl"
            self._place(whole, target)
            if here is not None and here != target:
                here.unlink()
            self._unpack_side(entry, _side_folder(target), scratch)
        return Known(entry, commit), cut

    def copy(self, entry: Entry) -> Tab:
        """Put a session here beside this PC's own: a new session, in a new worktree on a
        new branch, holding what the other PC's does."""
        self._need_project(entry)
        session_id = str(uuid.uuid4())
        changes = {entry.session_id: session_id}
        slug = entry.slug
        tab = replace(tab_for(entry), session_id=session_id)
        with tempfile.TemporaryDirectory(prefix="agent-terminal-") as temporary:
            scratch = Path(temporary)
            whole = self._fetch_transcript(entry, None, 0, scratch)
            if entry.work is not None:
                self._fetch_work(entry, scratch)
                old = Path(entry.tab["cwd"])
                tree, branch = self._free_name(entry, old)
                carry_work.restore(
                    self._repository(entry), tree, session_id, replace(entry.work, branch=branch)
                )
                tab = replace(tab, cwd=str(tree), carried=True)
                # As JSON spells them, its quotes left off.
                changes[json.dumps(str(old))[1:-1]] = json.dumps(str(tree))[1:-1]
                slug = claude_transcript_dir(self._home, tree).name
            rewritten = scratch / "copy.jsonl"
            carry_transcript.rewrite(whole, rewritten, changes)
            target = self._home / "projects" / slug / f"{session_id}.jsonl"
            self._place(rewritten, target)
            self._unpack_side(entry, _side_folder(target), scratch)
        return tab

    @staticmethod
    def _need_project(entry: Entry) -> None:
        if not Path(entry.tab["project_path"]).is_dir():
            raise CarryError(f"{entry.tab['project_path']} is not on this PC: clone it first")

    @staticmethod
    def _repository(entry: Entry) -> Path:
        project = Path(entry.tab["project_path"])
        repository = gitinfo.main_checkout(project)
        if repository is None or not entry.tab["cwd"]:
            raise CarryError(f"{project} is not a git repository on this PC")
        if Path(entry.tab["cwd"]).resolve() == repository.resolve():
            raise CarryError(f"{project} is not a worktree")
        return repository

    @staticmethod
    def _own_transcript(here: Path | None, entry: Entry, known: Known | None) -> int:
        """How many of the entry's parts the transcript here holds. Raises `Diverged` if it
        holds anything besides them that this PC has not saved."""
        if here is None:
            return 0
        mine = known.entry.parts if known is not None else ()
        # Apart, as each names its own states of the file, some at the same length.
        if not any(carry_transcript.is_saved(here, parts) for parts in (entry.parts, mine)):
            raise Diverged("this PC's conversation has gone on by itself")
        return carry_transcript.held_parts(here, entry.parts)

    def _fetch_transcript(self, entry: Entry, here: Path | None, held: int, scratch: Path) -> Path:
        wanted = entry.parts[held:]
        packed = [scratch / f"{number}.gz" for number in range(len(wanted))]
        if wanted:
            blobs = (part.blob for part in wanted)
            self._store.get(dict(zip(blobs, packed, strict=True)))
        whole = scratch / "whole.jsonl"
        try:
            carry_transcript.assemble(here, held, entry.parts, packed, whole)
        except (ValueError, EOFError, OSError) as exc:
            raise CarryError(f"could not rebuild the conversation: {exc}") from exc
        return whole

    def _fetch_work(self, entry: Entry, scratch: Path) -> None:
        if entry.work is None:
            return
        bundled = None
        if entry.bundle:
            bundled = scratch / "work.bundle"
            self._store.get({entry.bundle: bundled})
        carry_work.fetch(self._repository(entry), entry.session_id, entry.work, bundled)

    def _unpack_side(self, entry: Entry, folder: Path, scratch: Path) -> None:
        if not entry.side:
            return
        packed = scratch / "side.zip"
        self._store.get({entry.side: packed})
        with zipfile.ZipFile(packed) as files:
            files.extractall(folder)  # drops `..` and drive letters from every name

    @staticmethod
    def _place(whole: Path, target: Path) -> None:
        """Beside the target first, so it is never seen half written."""
        target.parent.mkdir(parents=True, exist_ok=True)
        part = target.with_name(target.name + ".part")
        shutil.copyfile(whole, part)
        part.replace(target)

    def _free_name(self, entry: Entry, old: Path) -> tuple[Path, str]:
        """A worktree folder and a branch no other uses, named for the PC they came from."""
        repository = self._repository(entry)
        branch = (entry.work.branch if entry.work else None) or f"worktree-{old.name}"
        for number in range(1, 100):
            end = f"-{short_name(entry.machine).lower()}" + (f"-{number}" if number > 1 else "")
            tree = old.with_name(old.name + end)
            try:
                gitinfo.run_git(
                    repository, "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}{end}"
                )
            except gitinfo.GitError:
                if not tree.exists():
                    return tree, branch + end
        raise CarryError(f"too many copies of {old.name}")
