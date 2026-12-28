"""Copy the page's libraries into `agent_terminal/web/vendor/` from their locked versions.

The page has no build step and an installed copy has no npm, so the libraries are
committed. `web-libraries/package.json` and its lock say which versions, and Dependabot
moves those two; this script makes the copies follow. It installs the lock into a
temporary folder, copies `FILES` byte for byte, and writes `web-libraries/copied.json`:
the version and SHA-256 of each copy. `tests/test_vendor_web.py` compares the three
offline, so a lock that moved without its copies fails the gate until this has run.

Usage:
    python scripts/vendor_web.py
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LIBRARIES = ROOT / "web-libraries"
VENDOR = ROOT / "agent_terminal" / "web" / "vendor"
MANIFEST = "package.json"
LOCK = "package-lock.json"
RECORD = "copied.json"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# `copy -> (package, the file inside it)`.
FILES = {
    "LICENSE": ("@xterm/xterm", "LICENSE"),
    "addon-fit.js": ("@xterm/addon-fit", "lib/addon-fit.js"),
    "addon-unicode11.js": ("@xterm/addon-unicode11", "lib/addon-unicode11.js"),
    "addon-web-links.js": ("@xterm/addon-web-links", "lib/addon-web-links.js"),
    "addon-webgl.js": ("@xterm/addon-webgl", "lib/addon-webgl.js"),
    "xterm.css": ("@xterm/xterm", "css/xterm.css"),
    "xterm.js": ("@xterm/xterm", "lib/xterm.js"),
}

Record = dict[str, dict[str, str]]


def locked_versions(lock: str) -> dict[str, str]:
    """`package -> version` for each package `package-lock.json` installs."""
    prefix = "node_modules/"
    packages = json.loads(lock)["packages"]
    return {
        path.removeprefix(prefix): entry["version"]
        for path, entry in packages.items()
        if path.startswith(prefix)
    }


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _problem(copy: Path, locked: str | None, copied: Mapping[str, str]) -> str | None:
    """How one copy differs from the `locked` version of its package, if it does."""
    name, package = copy.name, FILES[copy.name][0]
    if not copy.is_file():
        return f"{name} is missing"
    if locked is None:
        return f"{name} comes from {package}, which is not locked"
    if copied.get("version") != locked:
        return f"{name} is {package} {copied.get('version')}, and {locked} is locked"
    if copied.get("sha256") != digest(copy):
        return f"{name} is not the file {package} {locked} ships"
    return None


def problems(versions: Mapping[str, str], record: Record, vendor: Path) -> list[str]:
    """Each way the copies in `vendor` differ from the locked versions."""
    unknown = sorted({path.name for path in vendor.iterdir()} - set(FILES))
    found = [f"{name} is copied from no locked package" for name in unknown]
    checked = (
        _problem(vendor / name, versions.get(package), record.get(name, {}))
        for name, (package, _) in FILES.items()
    )
    return found + [problem for problem in checked if problem]


def copy_files(modules: Path, versions: Mapping[str, str], vendor: Path) -> Record:
    """Copy `FILES` out of an installed `node_modules`, and what to record of them."""
    record: Record = {}
    for name, (package, inside) in FILES.items():
        shutil.copyfile(modules / package / inside, vendor / name)
        record[name] = {"version": versions[package], "sha256": digest(vendor / name)}
    return record


def install(libraries: Path, into: Path) -> Path:
    """Install the lock in `libraries` under `into`; the `node_modules` it made."""
    npm = shutil.which("npm")
    if npm is None:
        raise SystemExit("vendor_web: no npm on PATH")
    for name in (MANIFEST, LOCK):
        shutil.copyfile(libraries / name, into / name)
    # `ci` checks every download against the lock's integrity hash.
    argv = [npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"]
    subprocess.run(argv, cwd=into, check=True, creationflags=NO_WINDOW)
    return into / "node_modules"


def main() -> int:
    versions = locked_versions((LIBRARIES / LOCK).read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory() as folder:
        record = copy_files(install(LIBRARIES, Path(folder)), versions, VENDOR)
    text = json.dumps(record, indent=2) + "\n"
    (LIBRARIES / RECORD).write_text(text, encoding="utf-8", newline="\n")
    print(f"vendor_web: copied {len(record)} files into {VENDOR.relative_to(ROOT).as_posix()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
