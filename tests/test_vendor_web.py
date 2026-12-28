"""The page's vendored libraries are the files their locked versions ship."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("vendor_web", ROOT / "scripts/vendor_web.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


web = load()


def lock_text(versions: dict[str, str]) -> str:
    packages: dict[str, dict[str, str]] = {"": {"name": "root"}}
    packages |= {f"node_modules/{name}": {"version": at} for name, at in versions.items()}
    return json.dumps({"packages": packages})


@pytest.fixture
def versions() -> dict[str, str]:
    return {package: "1.0.0" for package, _ in web.FILES.values()}


@pytest.fixture
def modules(tmp_path: Path) -> Path:
    """A `node_modules` holding every file the script copies, none ending in a newline."""
    root = tmp_path / "node_modules"
    for package, inside in web.FILES.values():
        path = root / package / inside
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(f"{package} {inside}".encode())
    return root


@pytest.fixture
def vendor(tmp_path: Path) -> Path:
    path = tmp_path / "vendor"
    path.mkdir()
    return path


def test_the_committed_copies_are_the_locked_versions() -> None:
    versions = web.locked_versions((web.LIBRARIES / web.LOCK).read_text(encoding="utf-8"))
    record = json.loads((web.LIBRARIES / web.RECORD).read_text(encoding="utf-8"))
    found = web.problems(versions, record, web.VENDOR)
    assert found == [], "run `python scripts/vendor_web.py` and commit what it changes"


def test_the_manifest_asks_for_exactly_the_packages_copied() -> None:
    manifest = json.loads((web.LIBRARIES / web.MANIFEST).read_text(encoding="utf-8"))
    assert set(manifest["dependencies"]) == {package for package, _ in web.FILES.values()}


def test_dependabot_reads_the_manifest() -> None:
    config = (ROOT / ".github/dependabot.yml").read_text(encoding="utf-8")
    assert f"- package-ecosystem: npm\n    directory: /{web.LIBRARIES.name}\n" in config


def test_locked_versions_leaves_out_the_project_itself() -> None:
    assert web.locked_versions(lock_text({"@a/b": "1.2.3"})) == {"@a/b": "1.2.3"}


def test_digest_is_the_sha256_of_the_bytes(tmp_path) -> None:
    path = tmp_path / "file"
    path.write_bytes(b"a\r\n")
    assert web.digest(path) == hashlib.sha256(b"a\r\n").hexdigest()


def test_fresh_copies_are_exact_and_have_no_problems(modules, versions, vendor) -> None:
    record = web.copy_files(modules, versions, vendor)
    assert (vendor / "xterm.js").read_bytes() == b"@xterm/xterm lib/xterm.js"
    assert web.problems(versions, record, vendor) == []


def test_a_lock_that_moved_without_its_copies_is_a_problem(modules, versions, vendor) -> None:
    record = web.copy_files(modules, versions, vendor)
    versions["@xterm/addon-fit"] = "1.1.0"
    assert web.problems(versions, record, vendor) == [
        "addon-fit.js is @xterm/addon-fit 1.0.0, and 1.1.0 is locked"
    ]


def test_an_edited_copy_is_a_problem(modules, versions, vendor) -> None:
    record = web.copy_files(modules, versions, vendor)
    (vendor / "xterm.css").write_bytes(b"edited")
    assert web.problems(versions, record, vendor) == [
        "xterm.css is not the file @xterm/xterm 1.0.0 ships"
    ]


def test_missing_unlocked_and_unknown_files_are_problems(modules, versions, vendor) -> None:
    record = web.copy_files(modules, versions, vendor)
    (vendor / "xterm.js").unlink()
    (vendor / "other.js").write_bytes(b"")
    del versions["@xterm/addon-webgl"]
    assert web.problems(versions, record, vendor) == [
        "other.js is copied from no locked package",
        "addon-webgl.js comes from @xterm/addon-webgl, which is not locked",
        "xterm.js is missing",
    ]


def test_install_runs_npm_ci_on_a_copy_of_the_lock(tmp_path, monkeypatch) -> None:
    libraries, into = tmp_path / "libraries", tmp_path / "into"
    for folder in (libraries, into):
        folder.mkdir()
    for name in (web.MANIFEST, web.LOCK):
        (libraries / name).write_text(name, encoding="utf-8")
    calls = []
    monkeypatch.setattr(web.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(web.subprocess, "run", lambda argv, **kw: calls.append((argv, kw)))

    assert web.install(libraries, into) == into / "node_modules"

    [(argv, options)] = calls
    assert argv[:3] == ["/bin/npm", "ci", "--ignore-scripts"]
    assert options["cwd"] == into
    assert options["check"] is True
    assert (into / web.LOCK).read_text(encoding="utf-8") == web.LOCK


def test_install_without_npm_says_so(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(web.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="no npm on PATH"):
        web.install(tmp_path, tmp_path)


def test_main_copies_and_records(tmp_path, modules, versions, vendor, monkeypatch) -> None:
    libraries = tmp_path / "libraries"
    libraries.mkdir()
    (libraries / web.LOCK).write_text(lock_text(versions), encoding="utf-8")
    monkeypatch.setattr(web, "ROOT", tmp_path)
    monkeypatch.setattr(web, "LIBRARIES", libraries)
    monkeypatch.setattr(web, "VENDOR", vendor)
    monkeypatch.setattr(web, "install", lambda source, into: modules)

    assert web.main() == 0

    record = json.loads((libraries / web.RECORD).read_text(encoding="utf-8"))
    assert web.problems(versions, record, vendor) == []
