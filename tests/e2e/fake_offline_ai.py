"""Stands in for offline-ai's checkout: a manifest naming one model a person starts, `main`,
and one that starts by itself, and a `serve.py` that notes what it was asked and does
nothing. No task, PC or model is touched."""

from __future__ import annotations

from pathlib import Path

PC = "MODEL-PC"
CALLS = "calls.txt"
REFUSED = "refused.txt"

MANIFEST = f"""\
from types import SimpleNamespace as S

def load():
    return S(
        hosts={{"gpu": S(hostname="{PC}"), "small": S(hostname="")}},
        roles={{
            "main": S(name="main", host="gpu", autostart=False),
            "fallback": S(name="fallback", host="small", autostart=True),
        }},
    )
"""
SERVE_LIBRARY = """\
def launched(role):
    return True
"""
# As the real one reports: a result line per role, and 1 when any of them failed.
SERVE = f"""\
import json, sys
from pathlib import Path

root = Path(__file__).resolve().parent.parent
with (root / "{CALLS}").open("a", encoding="utf-8") as calls:
    calls.write(" ".join(sys.argv[1:]) + "\\n")
refused = root / "{REFUSED}"
result = {{"error": refused.read_text(encoding="utf-8")}} if refused.exists() else {{"task": True}}
print(f"{{sys.argv[-1]:16}} gpu              {{json.dumps(result)}}")
print("PROBLEMS: see serve.json" if refused.exists() else "ok: see serve.json")
sys.exit(1 if refused.exists() else 0)
"""


def install(checkout: Path) -> Path:
    files = {
        "models.toml": "",
        "offline_ai/__init__.py": "",
        "offline_ai/manifest.py": MANIFEST,
        "offline_ai/serve.py": SERVE_LIBRARY,
        "scripts/serve.py": SERVE,
    }
    for name, text in files.items():
        path = checkout / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return checkout


def calls(checkout: Path) -> list[str]:
    """What `serve.py` was asked, in order."""
    path = checkout / CALLS
    return path.read_text(encoding="utf-8").splitlines() if path.exists() else []


def refuse(checkout: Path, why: str) -> None:
    """Have `serve.py` fail from here on, saying `why`."""
    (checkout / REFUSED).write_text(why, encoding="utf-8")
