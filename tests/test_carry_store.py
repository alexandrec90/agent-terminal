"""Where the PCs leave their sessions (`carry_store.py`). No test reaches a real PC: the
SFTP one runs a stand-in that carries its commands out on a folder."""

import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from agent_terminal import carry_store
from agent_terminal.carry_store import (
    ROOT,
    FolderStore,
    SftpStore,
    Store,
    StoreError,
    open_store,
    this_machine,
)

BLOB = "blobs/one/session/0-abc.gz"
INDEX = "machines/one.json"


class FakeSftp:
    """`sftp -b -` against a folder, as the real one behaves: it prints each command, and
    stops at the first to fail unless it begins with `-`."""

    def __init__(self, home: Path) -> None:
        self.home = home
        self.argv: list[str] = []
        self.batches: list[list[str]] = []
        self.fail = ""
        self.hide = ""

    def run(self, argv, **options):
        self.argv = argv
        lines = options["input"].splitlines()
        self.batches.append(lines)
        if self.fail:
            stderr = f"** WARNING: old server\n{self.fail}\n"
            return SimpleNamespace(returncode=255, stdout="", stderr=stderr)
        out = []
        for line in lines:
            out.append(f"sftp> {line}")
            try:
                out += self.do(line.removeprefix("-"))
            except OSError as exc:
                if not line.startswith("-"):
                    return SimpleNamespace(returncode=1, stdout="", stderr=str(exc))
        return SimpleNamespace(returncode=0, stdout="\n".join(out), stderr="")

    def do(self, line: str) -> list[str]:
        verb, *rest = line.split(" ")
        paths = [part.strip('"') for part in rest if part != "-1"]
        if verb == "mkdir":
            (self.home / paths[0]).mkdir()
        elif verb == "put":
            (self.home / paths[1]).write_bytes(Path(paths[0]).read_bytes())
        elif verb == "rename":
            (self.home / paths[0]).replace(self.home / paths[1])
        elif verb == "rm":
            (self.home / paths[0]).unlink()
        elif verb == "ls":
            return self.listed(paths[0])
        elif verb == "get" and "*" in paths[0]:
            for name in self.listed(paths[0]):
                if Path(name).name != self.hide:
                    (Path(paths[1]) / Path(name).name).write_bytes((self.home / name).read_bytes())
        elif verb == "get":
            Path(paths[1]).write_bytes((self.home / paths[0]).read_bytes())
        return []

    def listed(self, pattern: str) -> list[str]:
        if "*" not in pattern:
            pattern += "/*"
        found = [path.relative_to(self.home).as_posix() for path in self.home.glob(pattern)]
        if not found:
            raise FileNotFoundError(pattern)
        return found


@pytest.fixture
def sftp(tmp_path, monkeypatch) -> FakeSftp:
    home = tmp_path / "far"
    home.mkdir()
    fake = FakeSftp(home)
    monkeypatch.setattr(carry_store.subprocess, "run", fake.run)
    return fake


@pytest.fixture(params=["folder", "sftp"])
def store(request, tmp_path):
    if request.param == "folder":
        return FolderStore(tmp_path / "far" / ROOT)
    request.getfixturevalue("sftp")
    return SftpStore("always-on")


def test_what_is_put_can_be_listed_read_and_removed(store, tmp_path):
    assert store.indexes() == {}
    assert store.blobs("one") == []
    source = tmp_path / "source"
    source.write_bytes(b"first")
    store.put({BLOB: source, INDEX: source})
    source.write_bytes(b"second")
    store.put({INDEX: source})
    assert store.indexes() == {"one": b"second"}
    assert store.blobs("one") == [BLOB]
    assert store.blobs("two") == []
    store.get({BLOB: tmp_path / "back"})
    assert (tmp_path / "back").read_bytes() == b"first"
    store.delete([BLOB, BLOB])
    assert store.blobs("one") == []
    store.delete([])


def test_a_missing_file_is_a_store_error(store, tmp_path):
    with pytest.raises(StoreError):
        store.get({BLOB: tmp_path / "back"})


def test_a_folder_that_cannot_be_written_is_a_store_error(tmp_path):
    (tmp_path / "file").write_text("")
    source = tmp_path / "source"
    source.write_text("")
    with pytest.raises(StoreError):
        FolderStore(tmp_path / "file").put({BLOB: source})


def test_sftp_never_asks_and_says_why_it_failed(sftp):
    sftp.fail = "ssh: connect to host always-on port 22: Connection timed out"
    with pytest.raises(StoreError, match=r"^always-on: ssh: connect .* timed out$"):
        SftpStore("always-on").indexes()
    assert "BatchMode=yes" in sftp.argv
    assert sftp.argv[-1] == "always-on"


def test_an_index_that_did_not_arrive_is_an_error_not_an_absence(sftp, tmp_path):
    source = tmp_path / "source"
    source.write_text("{}")
    store = SftpStore("always-on")
    store.put({INDEX: source, "machines/two.json": source})
    sftp.hide = "two.json"
    with pytest.raises(StoreError, match="every PC"):
        store.indexes()


@pytest.mark.parametrize("error", [OSError("no sftp"), subprocess.TimeoutExpired("sftp", 1)])
def test_sftp_that_cannot_run_is_a_store_error(monkeypatch, error):
    def refuse(*_args, **_kwargs):
        raise error

    monkeypatch.setattr(carry_store.subprocess, "run", refuse)
    with pytest.raises(StoreError, match="always-on"):
        SftpStore("always-on").delete([BLOB])


def test_a_path_with_a_quote_never_reaches_sftp(sftp, tmp_path):
    with pytest.raises(StoreError, match="not a path"):
        SftpStore("always-on").get({'a" "b': tmp_path / "x"})
    assert sftp.batches == []


@pytest.mark.parametrize("host", ["-oProxyCommand=x", "a b", ""])
def test_a_host_that_is_no_name_is_refused(host):
    with pytest.raises(ValueError, match="not an SSH host"):
        SftpStore(host)


def test_open_store_reads_a_name_a_folder_or_nothing(tmp_path):
    assert open_store("") is None
    assert isinstance(open_store(str(tmp_path / "x")), FolderStore)
    assert isinstance(open_store("always-on", "laptop"), SftpStore)
    own: Store | None = open_store("Always-On", "ALWAYS-ON")
    assert isinstance(own, FolderStore), "the PC that keeps it needs no SSH to itself"


def test_this_machine_is_fit_for_a_file_name(monkeypatch):
    monkeypatch.setattr(carry_store.socket, "gethostname", lambda: "Alex's PC.local")
    assert this_machine() == "Alex-s-PC-local"
