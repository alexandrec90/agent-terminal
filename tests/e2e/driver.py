"""Runs the real app and drives its real window over the DevTools protocol."""

from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import aiohttp

from agent_terminal.host_protocol import read_address
from agent_terminal.instance import WINDOW_TITLE
from agent_terminal.pty_session import kill_tree
from agent_terminal.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
FAKE_AGENT = Path(__file__).with_name("fake-agent.ps1")
FAKE_GH = Path(__file__).with_name("fake-gh.cmd")
WM_CLOSE = 0x0010
WAIT_SECONDS = 25.0
# The first window a run opens: WebView2's first start on a freshly imaged runner. On
# a34f92d (run 46768859268) the first two launches of the run never showed a window in
# 25 s each, one with the DevTools port silent and one at `about:blank`, and the next 51,
# each with a profile of its own, appeared in seconds: the cost is the runtime's, once.
COLD_START_SECONDS = 90.0
POLL_SECONDS = 0.1
GIT_IDENTITY = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.com",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.com",
}
# Where each run's fake Claude home sits: straight under the system temp directory.
CLAUDE_HOMES = "at-ch"
# The shell every tab the app opens starts, as the app reads its default.
SHELL = Settings.model_fields["shell"].default


def missing_shell(which: Callable[[str], str | None] = shutil.which) -> str:
    """Why this machine cannot run the app's tabs; "" when it can.

    Without it on PATH every tab exits as it opens, and the tests waiting on one time out
    with "tab never became ready" -- 31 of 53 on a PC with no PowerShell 7 (07a58864),
    which read as 31 app bugs to the fixer reproducing them.
    """
    if which(SHELL):
        return ""
    return (
        f"{SHELL} is not on PATH, and every tab the app opens starts it: install "
        "PowerShell 7 (winget install Microsoft.PowerShell), then open a new shell"
    )


class FirstLaunch:
    """How long a launch may take to show its window: `cold` seconds for the first launch
    of the run, `WAIT_SECONDS` for every later one.

    Spent by the first launch whether its window came or not, so a window that never
    comes fails each later test in `WAIT_SECONDS`, not `cold`, and a broken run stays short.
    """

    def __init__(self, cold: float = COLD_START_SECONDS) -> None:
        self.cold = cold
        self.spent = False

    def seconds(self) -> float:
        if self.spent:
            return WAIT_SECONDS
        self.spent = True
        return max(self.cold, WAIT_SECONDS)


LAUNCH = FirstLaunch()


def claude_home(base: Path) -> Path:
    """The fake Claude home of the app run at `base`, outside `base` and short.

    A transcript lives at `<home>/projects/<the worktree's path, encoded>/<id>.jsonl`, and
    the worktree is under `base`, so a home inside `base` spells `base` twice: 265 to 290
    characters on a PC without long paths enabled, past `MAX_PATH`, and two tests failed
    to write their transcript on the workstation. Named by `base`, so a test can write
    into it before the app starts and a second app at `base` reads the same one.
    """
    digest = hashlib.sha256(str(base).encode("utf-8")).hexdigest()[:12]
    return Path(tempfile.gettempdir()) / CLAUDE_HOMES / digest


# Every part the user acts on, in the top-most layer: an open modal dialog, else the page.
# Each is scrolled into view the way the user would scroll to it, and must then lie inside
# the window and be what a click at its centre lands on: not clipped, not under a sticky
# footer, not past an edge no scroll reaches. Returns one line per part that fails.
UNREACHABLE = """(() => {
  const dialogs = [...document.querySelectorAll('dialog')].filter((d) => d.open);
  const layer = dialogs.at(-1) ?? document.body;
  const faults = [];
  const name = (el) => el.id ? '#' + el.id
    : `${el.tagName.toLowerCase()} "${(el.textContent || el.placeholder || '').trim().slice(0, 30)}"`;
  const outside = (r) => r.top < 0 || r.left < 0 || r.bottom > innerHeight + 0.5
    || r.right > innerWidth + 0.5;
  if (layer !== document.body && outside(layer.getBoundingClientRect())) {
    faults.push(`${name(layer)} runs past the window`);
  }
  const parts = layer.querySelectorAll(
    'button, input, select, textarea, summary, a[href], label.choice, [role="option"]');
  for (const el of parts) {
    if (!el.checkVisibility({ opacityProperty: true, visibilityProperty: true })) continue;
    if (layer === document.body && el.closest('dialog')) continue;
    el.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    if (outside(r)) { faults.push(`${name(el)} cannot be scrolled into the window`); continue; }
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    if (!hit || !(el.contains(hit) || hit.contains(el) || hit.closest('label')?.contains(el))) {
      faults.push(`${name(el)} is covered by ${hit ? name(hit) : 'nothing'}`);
    }
  }
  return faults;
})()"""


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


LOG_TAIL_LINES = 40


def tail(path: Path) -> str:
    """The last lines of `path`, or why there are none."""
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError as error:
        return f"(unreadable: {error})"
    return "\n".join(lines[-LOG_TAIL_LINES:]) or "(empty)"


BROWSER_PROCESSES = (
    "Get-CimInstance Win32_Process -Filter \"Name='msedgewebview2.exe'\""
    " | Where-Object { $_.CommandLine -notmatch '--type=' }"
    ' | ForEach-Object { "$($_.ProcessId) $($_.CommandLine)" }'
)


def renderers() -> str:
    """Each WebView2 browser process and the command line it was given: none means the
    window's renderer never started, and the line shows whether it was told to open a
    debugging port."""
    try:
        done = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", BROWSER_PROCESSES],  # noqa: S607 - the app's own shell, from PATH as it finds it
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return f"(listing them failed: {error})"
    return done.stdout.strip() or done.stderr.strip() or "(none)"


def truthy(expression: str) -> str:
    """`expression` wrapped to report whether JavaScript finds it true, beside its value."""
    return f"(() => {{ const value = ({expression}); return {{ truthy: !!value, value }}; }})()"


def no_window(what: str, seen: str, logs: list[Path], processes: str = "") -> str:
    """Why no page could be attached to: `what` happened, what the debugging port last
    answered, the WebView2 processes, and the tail of each of the app's `logs`, which are
    otherwise left in a temp folder the runner throws away."""
    parts = [what, f"the debugging port answered: {seen}"]
    if processes:
        parts.append(f"WebView2 processes:\n{processes}")
    parts += [f"{log}:\n{tail(log)}" for log in logs]
    return "\n".join(parts)


# What the page itself knows of why it never had its state: an empty app log says only
# that it never sent a message. Which module ran, how far the document got, what the
# reload guard counted, and every script or socket request that did not come back whole.
PAGE_FACTS = (
    "JSON.stringify({"
    " readyState: document.readyState,"
    " modulesRan: typeof window.__agentTerminal === 'object',"
    " reloads: sessionStorage.getItem('agent-terminal:vendor-reloads'),"
    " note: sessionStorage.getItem('agent-terminal:vendor-note'),"
    " requests: performance.getEntriesByType('resource').map((e) =>"
    "  `${new URL(e.name).pathname} ${e.responseStatus ?? '?'} ${e.decodedBodySize}B ${e.transferSize}T`)"
    "})"
)


class DevToolsError(RuntimeError):
    """DevTools refused a call, as it does an evaluation while the page changes document.
    A script that throws in the page is a plain `RuntimeError` from `Window.js`."""


class Window:
    """One DevTools session on the app's page."""

    def __init__(self, ws: aiohttp.ClientWebSocketResponse) -> None:
        self._ws = ws
        self._next_id = 0

    async def _call(self, method: str, **params: Any) -> dict[str, Any]:
        self._next_id += 1
        message_id = self._next_id
        await self._ws.send_json({"id": message_id, "method": method, "params": params})
        while True:
            reply = await self._ws.receive_json()
            if reply.get("id") == message_id:
                if "error" in reply:
                    raise DevToolsError(f"{method}: {reply['error']}")
                return reply["result"]

    async def js(self, expression: str) -> Any:
        """Evaluate in the page, awaiting a promise, and return the value."""
        result = await self._call(
            "Runtime.evaluate", expression=expression, awaitPromise=True, returnByValue=True
        )
        if "exceptionDetails" in result:
            raise RuntimeError(f"{expression}: {result['exceptionDetails']}")
        return result["result"].get("value")

    async def wait(self, expression: str, what: str) -> Any:
        """Poll a page expression until it is truthy, as the page judges it: an element
        comes back by value as `{}`, which Python would take for false forever."""
        deadline = time.monotonic() + WAIT_SECONDS
        refused = ""
        while time.monotonic() < deadline:
            try:
                seen = await self.js(truthy(expression))
            except DevToolsError as error:
                # A page between documents, as one reloading is: it is only asked again.
                refused = f" (last refused: {error})"
            else:
                if seen["truthy"]:
                    return seen.get("value")
            await asyncio.sleep(POLL_SECONDS)
        raise AssertionError(f"timed out waiting for {what}: {expression}{refused}")

    async def page_facts(self) -> str:
        """`PAGE_FACTS`, or why the page could not say: it is asked only once a wait has
        already failed, so it must not raise in place of that failure."""
        try:
            return str(await self.js(PAGE_FACTS))
        except (RuntimeError, OSError, TypeError) as error:
            return f"(the page could not say: {error})"

    async def click(self, selector: str) -> None:
        await self.js(f"document.querySelector({json.dumps(selector)}).click()")

    async def hover_at(self, selector: str, dx: int, dy: int) -> tuple[float, float]:
        """Move the real pointer to `dx`, `dy` from an element's corner. Returns the point."""
        box = await self.js(
            f"(() => {{ const box = document.querySelector({json.dumps(selector)})"
            ".getBoundingClientRect(); return {x: box.left, y: box.top}; })()"
        )
        x, y = box["x"] + dx, box["y"] + dy
        await self._call("Input.dispatchMouseEvent", type="mouseMoved", x=x, y=y)
        return x, y

    async def click_at(self, selector: str, dx: int, dy: int) -> None:
        """Click with the real pointer, for what only follows it, as a terminal's links do."""
        x, y = await self.hover_at(selector, dx, dy)
        for kind in ("mousePressed", "mouseReleased"):
            await self._call(
                "Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1
            )

    async def right_click(self, selector: str) -> None:
        await self.js(
            f"document.querySelector({json.dumps(selector)}).dispatchEvent("
            "new MouseEvent('contextmenu', {bubbles: true, cancelable: true}))"
        )

    async def drag(self, source: str, target: str, *, below: bool = False) -> None:
        """Drag `source` onto the top or bottom quarter of `target`, through the events
        the browser sends for a real drag."""
        await self.js(
            "(() => {"
            f" const source = document.querySelector({json.dumps(source)});"
            f" const target = document.querySelector({json.dumps(target)});"
            " const box = target.getBoundingClientRect();"
            f" const y = box.top + box.height * ({'0.75' if below else '0.25'});"
            " const dataTransfer = new DataTransfer();"
            " const send = (element, type) => element.dispatchEvent(new DragEvent(type,"
            "  {bubbles: true, cancelable: true, clientX: box.left + 4, clientY: y, dataTransfer}));"
            " send(source, 'dragstart');"
            " send(target, 'dragover');"
            " send(target, 'drop');"
            " send(source, 'dragend');"
            "})()"
        )

    async def drag_by(self, selector: str, dx: int) -> None:
        """Press on an element and drag it sideways with the real mouse."""
        box = await self.js(
            f"document.querySelector({json.dumps(selector)}).getBoundingClientRect().toJSON()"
        )
        x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
        for kind, at, buttons in (
            ("mouseMoved", x, 0),
            ("mousePressed", x, 1),
            ("mouseMoved", x + dx, 1),
            ("mouseReleased", x + dx, 0),
        ):
            button = "none" if kind == "mouseMoved" and not buttons else "left"
            await self._call(
                "Input.dispatchMouseEvent",
                type=kind,
                x=at,
                y=y,
                button=button,
                buttons=buttons,
                clickCount=0 if kind == "mouseMoved" else 1,
            )

    async def set_viewport(self, width: int, height: int) -> None:
        """Size the page as a window of that size would, resize event included."""
        await self._call(
            "Emulation.setDeviceMetricsOverride",
            width=width,
            height=height,
            deviceScaleFactor=0,
            mobile=False,
        )
        await self.wait(f"innerWidth === {width} && innerHeight === {height}", "the resize")

    async def block_urls(self, patterns: list[str]) -> None:
        """Fail every request matching one of `patterns`, uncached; `[]` lifts the block."""
        await self._call("Network.enable")
        await self._call("Network.setCacheDisabled", cacheDisabled=bool(patterns))
        await self._call("Network.setBlockedURLs", urls=patterns)

    async def before_each_document(self, script: str) -> None:
        """Run `script` in every document the page loads from now on, before its own.
        For what `block_urls` cannot reach: DevTools does not block a WebSocket."""
        await self._call("Page.enable")
        await self._call("Page.addScriptToEvaluateOnNewDocument", source=script)

    async def unreachable(self) -> list[str]:
        """Each part of the top-most layer the user could not scroll to and click."""
        return await self.js(UNREACHABLE)

    async def screenshot(self, path: Path) -> None:
        shot = await self._call("Page.captureScreenshot", format="png")
        await asyncio.to_thread(path.write_bytes, base64.b64decode(shot["data"]))

    async def choose_project(self, project: str) -> None:
        """Open the dialog from the "+" outside the groups and pick a listed project."""
        button = (
            "[...document.querySelectorAll('.project')]"
            f".find(b => b.textContent === {json.dumps(project)})"
        )
        await self.click("#new-group")
        await self.wait(f"!!{button}", "project button")
        await self.js(f"{button}.click()")
        await self.dialog_ready()

    async def choose_path(self, path: Path) -> None:
        """Open the dialog and paste a folder's path, as for one that is not listed."""
        await self.click("#new-group")
        await self.type_path(str(path))

    async def type_path(self, path: str) -> None:
        await self.js(
            "(() => { const input = document.getElementById('folder-path');"
            f"input.value = {json.dumps(path)};"
            "input.dispatchEvent(new Event('input', {bubbles: true})); })()"
        )

    async def dialog_ready(self) -> None:
        """Wait for the backend's answer about the chosen folder."""
        await self.wait("!document.getElementById('new-tab-start').disabled", "the folder's facts")

    async def set_worktree(self, on: bool) -> None:
        """Click the worktree box only if it is not already as wanted: it starts checked."""
        if await self.js("document.getElementById('worktree').checked") != on:
            await self.click("#worktree")

    async def start_session(self, agent: str = "claude", worktree: bool | None = False) -> None:
        """Start from the dialog; `worktree=None` leaves the box as it stands."""
        await self.dialog_ready()
        await self.click(f"input[name=agent][value={agent}]")
        if worktree is not None:
            await self.set_worktree(worktree)
        await self.click("#new-tab-start")

    async def new_tab(self, project: str, agent: str = "claude", worktree: bool = False) -> None:
        """Use the dialog, as the user does, from the "+" outside the groups."""
        await self.choose_project(project)
        await self.start_session(agent, worktree)

    async def notes(self) -> str:
        """What the dialog is warning about."""
        return await self.js("document.getElementById('folder-notes').textContent")

    async def review_text(self) -> str:
        return await self.js("document.getElementById('review').textContent")

    async def type_into(self, tab_id: str, text: str) -> None:
        """Type into a tab through its page-side input path."""
        await self.js(
            f"window.__agentTerminal.send({{type:'input', id:{json.dumps(tab_id)}, data:{json.dumps(text)}}})"
        )

    async def press_enter(self, modifiers: int = 0) -> None:
        """Press Enter on the focused element. `modifiers` is DevTools': 2 Ctrl, 8 Shift."""
        key = {
            "key": "Enter",
            "code": "Enter",
            "windowsVirtualKeyCode": 13,
            "modifiers": modifiers,
        }
        # `text` is what makes the browser follow the keydown with a keypress.
        await self._call("Input.dispatchKeyEvent", type="keyDown", text="\r", **key)
        await self._call("Input.dispatchKeyEvent", type="keyUp", **key)

    async def tabs(self) -> list[dict[str, Any]]:
        return await self.js("window.__agentTerminal.tabs()")

    async def tab_class(self, tab_id: str) -> str:
        return await self.js(f"document.querySelector('[data-id=\"{tab_id}\"]')?.className ?? ''")

    async def wait_class(self, tab_id: str, predicate: Callable[[str], bool], what: str) -> str:
        deadline = time.monotonic() + WAIT_SECONDS
        current = ""
        while time.monotonic() < deadline:
            current = await self.tab_class(tab_id)
            if predicate(current):
                return current
            await asyncio.sleep(POLL_SECONDS)
        raise AssertionError(f"tab never became {what}; class is {current!r}")


class App:
    """The app under test, with its data and projects in a temp directory."""

    root = ROOT

    def __init__(self, base: Path, *, real_agents: bool = False) -> None:
        self.base = base
        self.claude_home = claude_home(base)
        self.projects = base / "projects"
        self.agent_log = base / "fake-agent.jsonl"
        self.claude_config = base / "claude.json"
        self.gh_state = base / "fake-gh.json"
        self.gh_log = base / "fake-gh.log"
        self.gh_repos = base / "fake-gh-repos.json"
        self.usage_reply = base / "usage-reply.json"
        self.devkit = base / "devkit"
        self.sync = base / "sync"
        self.port = free_port()
        # Never this PC's own model router; a test wanting one gives a `FakeRouter`'s.
        self.router_url = f"http://127.0.0.1:{free_port()}"
        self.real_agents = real_agents
        self.process: subprocess.Popen[bytes] | None = None
        # The app a restart started: no child of `process`, so tracked by its pid.
        self.followed: int | None = None
        self.session: aiohttp.ClientSession | None = None
        self.window: Window | None = None

    def env(self) -> dict[str, str]:
        env = dict(os.environ)
        env["AGENT_TERMINAL_DEBUG_PORT"] = str(self.port)
        env["AGENT_TERMINAL_DATA_DIR"] = str(self.base / "data")
        env["AGENT_TERMINAL_PROJECTS_ROOT"] = str(self.projects)
        # Never the PC that keeps this user's sessions.
        env["AGENT_TERMINAL_SYNC_HOST"] = str(self.sync)
        env["FAKE_AGENT_LOG"] = str(self.agent_log)
        env["FAKE_AGENT_PYTHON"] = sys.executable
        if not self.real_agents:
            env["AGENT_TERMINAL_CLAUDE_COMMAND"] = str(FAKE_AGENT)
            env["AGENT_TERMINAL_CODEX_COMMAND"] = str(FAKE_AGENT)
            env["AGENT_TERMINAL_CLAUDE_HOME"] = str(self.claude_home)
            env["AGENT_TERMINAL_CODEX_HOME"] = str(self.base / "codex-home")
            env["AGENT_TERMINAL_CLAUDE_CONFIG_FILE"] = str(self.claude_config)
            env["AGENT_TERMINAL_GH_COMMAND"] = str(FAKE_GH)
            env["AGENT_TERMINAL_PR_POLL_SECONDS"] = "1"
            env["AGENT_TERMINAL_LOCAL_ROUTER_URL"] = self.router_url
            env["AGENT_TERMINAL_LOCAL_CLIENTS_DIR"] = str(self.base / "offline-ai" / "clients")
            # Empty unless a test puts `fake_offline_ai`'s stand-in there.
            env["AGENT_TERMINAL_OFFLINE_AI_DIR"] = str(self.base / "offline-ai")
            # Never Anthropic's: a file a test writes, read as the endpoint's reply.
            env["AGENT_TERMINAL_USAGE_URL"] = self.usage_reply.as_uri()
            env["AGENT_TERMINAL_USAGE_POLL_SECONDS"] = "1"
            env["FAKE_GH_STATE"] = str(self.gh_state)
            env["FAKE_GH_LOG"] = str(self.gh_log)
            env["FAKE_GH_REPOS"] = str(self.gh_repos)
            # Empty unless a test writes a stand-in `scripts/new-project.py` into it.
            env["AGENT_TERMINAL_DEVKIT_DIR"] = str(self.devkit)
            env["AGENT_TERMINAL_PYTHON_COMMAND"] = sys.executable
            env.update(GIT_IDENTITY)
        return env

    @staticmethod
    def command() -> list[str]:
        return [sys.executable, "-m", "agent_terminal"]

    @property
    def log_file(self) -> Path:
        return self.base / "data" / "agent-terminal.log"

    @property
    def output_file(self) -> Path:
        """What the app printed: pywebview reports a renderer it could not start there,
        not in the app's log."""
        return self.base / "app-output.log"

    def _no_window(self, what: str, seen: str) -> str:
        return no_window(what, seen, self._logs(), renderers())

    def _page_url(self, watch_process: bool = True) -> str:
        seconds = LAUNCH.seconds()
        deadline = time.monotonic() + seconds
        seen = "nothing: the port never answered"
        while time.monotonic() < deadline:
            if watch_process and self.process is not None and self.process.poll() is not None:
                raise AssertionError(
                    self._no_window(f"app exited with {self.process.returncode}", seen)
                )
            try:
                url = f"http://127.0.0.1:{self.port}/json"
                with urllib.request.urlopen(url, timeout=1) as response:
                    targets = json.load(response)
                seen = json.dumps(targets)
                pages = [
                    t for t in targets if t.get("type") == "page" and "token=" in t.get("url", "")
                ]
                if pages:
                    return pages[0]["webSocketDebuggerUrl"]
            except OSError as error:
                if seen.startswith("nothing"):
                    seen = f"nothing: the port never answered ({error})"
            time.sleep(0.2)
        what = f"the window never appeared in {seconds:g} s"
        raise AssertionError(self._no_window(what, seen))

    def _launch(self) -> str:
        self.base.mkdir(parents=True, exist_ok=True)
        with self.output_file.open("ab") as output:
            self.process = subprocess.Popen(
                self.command(), cwd=ROOT, env=self.env(), stdout=output, stderr=output
            )
        return self._page_url()

    async def _attach(self, debugger: str) -> Window:
        self.session = aiohttp.ClientSession()
        ws = await self.session.ws_connect(debugger, max_msg_size=64 * 1024 * 1024)
        self.window = Window(ws)
        try:
            await self.window.wait("window.__agentTerminal?.ready()", "the page to connect")
        except AssertionError as error:
            # The app's own logs say why its first state never came; without them a CI
            # run shows only the timeout, and its temp folder is thrown away.
            facts = await self.window.page_facts()
            seen = f"{debugger}, attached, but the page never had its state: {facts}"
            raise AssertionError(no_window(str(error), seen, self._logs())) from error
        return self.window

    def _logs(self) -> list[Path]:
        return [self.log_file, self.output_file]

    async def start(self) -> Window:
        return await self._attach(await asyncio.to_thread(self._launch))

    @property
    def pid_file(self) -> Path:
        return self.base / "data" / "agent-terminal.pid"

    def app_pid(self) -> int | None:
        """The running app's own pid, as it records it: below any venv launcher."""
        try:
            return int(self.pid_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _restarted(self, before: int | None) -> str:
        """Wait for the app the restart helper started, and its page."""
        assert self.process is not None
        code = self.process.wait(WAIT_SECONDS)
        assert code == 0, f"the app exited {code} for its restart"
        deadline = time.monotonic() + WAIT_SECONDS * 2
        while time.monotonic() < deadline:
            pid = self.app_pid()
            if pid is not None and pid != before:
                self.followed = pid
                return self._page_url(watch_process=False)
            time.sleep(0.2)
        raise AssertionError("no app came back after the restart")

    async def follow_restart(self, before: int | None) -> Window:
        """After the page asked for a restart: the window that comes back."""
        await self.dispose()
        return await self._attach(await asyncio.to_thread(self._restarted, before))

    async def close_followed_window(self) -> None:
        """Close the window of the app a restart started, and wait for that app to end."""
        assert self.followed is not None
        await asyncio.to_thread(self._post_close, self.followed)
        await self.dispose()
        deadline = time.monotonic() + WAIT_SECONDS
        while time.monotonic() < deadline:
            if not await asyncio.to_thread(self.running, self.followed):
                return
            await asyncio.sleep(0.2)
        raise AssertionError("the restarted app did not exit")

    @staticmethod
    def running(pid: int) -> bool:
        check = f"[bool](Get-Process -Id {pid} -ErrorAction Ignore)"
        found = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", check],  # noqa: S607 - pwsh from PATH, as the app runs it
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return found.stdout.strip() == "True"

    @staticmethod
    def _process_tree(pid: int) -> set[int]:
        """`pid` and everything under it: a venv's `python.exe` and `agent-terminal.exe`
        are launchers, so the app and its window sit one or two levels below the process
        `Popen` returned."""
        script = (
            "$all = Get-CimInstance Win32_Process;"
            f"$tree = @({pid});"
            "do { $more = @($all | Where-Object {"
            " $_.ParentProcessId -in $tree -and $_.ProcessId -notin $tree"
            " } | ForEach-Object { $_.ProcessId }); $tree += $more } while ($more);"
            "$tree"
        )
        found = subprocess.run(
            ["pwsh", "-NoProfile", "-Command", script],  # noqa: S607 - pwsh from PATH, as the app runs it
            capture_output=True,
            text=True,
            check=True,
            timeout=30,
        )
        return {int(line) for line in found.stdout.split()}

    def _post_close(self, pid: int) -> None:
        """Send WM_CLOSE, which is what the title bar's X sends, to this process's window.
        Found by owner, as a title would also match a copy of the app in real use."""
        if sys.platform != "win32":
            raise AssertionError("the window exists on Windows alone")
        user32 = ctypes.WinDLL("user32")
        owners = self._process_tree(pid)
        windows: list[int] = []

        @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
        def visit(window: int, _context: int) -> bool:
            owner = ctypes.c_ulong()
            user32.GetWindowThreadProcessId(ctypes.c_void_p(window), ctypes.byref(owner))
            title = ctypes.create_unicode_buffer(64)
            user32.GetWindowTextW(ctypes.c_void_p(window), title, 64)
            if owner.value in owners and title.value == WINDOW_TITLE:
                windows.append(window)
            return True

        user32.EnumWindows(visit, None)
        assert windows, f"process {pid} has no window titled {WINDOW_TITLE!r}"
        user32.PostMessageW(ctypes.c_void_p(windows[0]), WM_CLOSE, None, None)

    async def close_window(self) -> None:
        """Close the window for real, so the app saves and shuts down as it does in use."""
        assert self.process is not None
        await asyncio.to_thread(self._post_close, self.process.pid)
        await self.dispose()
        code = await asyncio.to_thread(self.process.wait, 30)
        assert code == 0, f"the app exited {code}"

    async def dispose(self) -> None:
        if self.session is not None:
            await self.session.close()
            self.session = None

    def host_pids(self) -> list[int]:
        """The pid of each session host publishing its address: one per host build."""
        found = []
        for path in sorted((self.base / "data").glob("host*.json")):
            address = read_address(path)
            if address is not None:
                found.append(address.pid)
        return found

    def host_pid(self) -> int | None:
        """The session host's pid while it publishes its address."""
        pids = self.host_pids()
        return pids[0] if pids else None

    def kill(self) -> None:
        """End the app and everything under it; killing the launcher alone orphans it.
        The session host and an app a restart started are under nothing of the test's,
        so each is ended by its own pid."""
        if self.process is not None and self.process.poll() is None:
            kill_tree(self.process.pid)
        for pid in (self.followed, *self.host_pids()):
            if pid is not None:
                kill_tree(pid)
