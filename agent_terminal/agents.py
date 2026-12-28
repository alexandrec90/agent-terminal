"""How each agent is launched, resumed and found again on disk.

A tab's process is PowerShell 7 with the agent run inside it, so leaving the agent
drops to a shell in the same place rather than closing the tab.
"""

from __future__ import annotations

import base64
import itertools
import json
import shlex
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType

from agent_terminal import opencode
from agent_terminal.attention import SHELL_RETURNED
from agent_terminal.gitinfo import folder_stands
from agent_terminal.settings import Settings
from agent_terminal.store import Tab

CLAUDE = "claude"
CODEX = "codex"
# Coding offline against the user's own models, through offline-ai's router. Which tool
# runs is the tab's `local_client`; which model answers is offline-ai's business, never
# this app's, so nothing here names one.
LOCAL = "local"
AGENTS = (CLAUDE, CODEX, LOCAL)

# The tools a local tab knows by name. Any other `local_client` is a command line.
CLAUDE_CLIENT = "claude"
OPENCODE_CLIENT = "opencode"
AIDER_CLIENT = "aider"
# offline-ai's configs, under `Settings.local_clients_dir`.
CLAUDE_PROFILE = Path("claude-code") / "settings.json"
OPENCODE_CONFIG = Path("opencode") / "opencode.json"
AIDER_CONFIG = Path("aider") / ".aider.conf.yml"
AIDER_METADATA = Path("aider") / ".aider.model.metadata.json"

# Set by a parent terminal or Claude session, and false for a tab's process. Started under
# a Claude session's identity, Claude writes no transcript, so the tab could never resume;
# the session-kind one also reads as "background worker" and stops status reporting. The
# user's own `CLAUDE_CODE_*` settings are not in this list and pass through.
INHERITED_ENV_TO_DROP = frozenset(
    {
        "CLAUDECODE",
        "CLAUDE_PID",
        "CLAUDE_CODE_BRIDGE_SESSION_ID",
        "CLAUDE_CODE_CHILD_SESSION",
        "CLAUDE_CODE_ENTRYPOINT",
        "WT_SESSION",
        "WT_PROFILE_ID",
    }
)
INHERITED_PREFIXES_TO_DROP = ("CLAUDE_CODE_SESSION_", "CLAUDE_CODE_MESSAGING_")

# What Claude Code names as the switch that "forces" its classic renderer.
CLASSIC_RENDERER = MappingProxyType({"CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN": "1"})

# PowerShell's spelling of the OSC 7501 `clear` that `attention.py` reads.
AGENT_RETURNED = f'"`e]{SHELL_RETURNED}`e\\"'

# Records before the first `cwd` in a real transcript: mode, owner, worktree state and
# file history. A generous bound, so a long transcript is never read whole.
TRANSCRIPT_LINES_TO_READ = 200


@dataclass(frozen=True)
class Launch:
    """One agent start: where it runs and the arguments after the executable."""

    cwd: str
    argv: list[str]
    # A resumed session has been run here before, so its agent will not ask for trust.
    resumes: bool = False
    # The agent cuts a worktree, which `claude -w` refuses to do in an untrusted folder.
    makes_worktree: bool = False
    # Set for this start alone, over the tab's environment.
    env: Mapping[str, str] = field(default_factory=dict)


def runs_claude(agent: str, client: str | None) -> bool:
    """Whether a tab of this kind runs Claude Code: a Claude tab, or a local one on
    offline-ai's settings profile. Such a tab reports OSC 7501, asks for trust, cuts its
    own worktree and resumes by session id, whatever model answers it."""
    return agent == CLAUDE or (agent == LOCAL and client == CLAUDE_CLIENT)


def speaks_claude(tab: Tab) -> bool:
    return runs_claude(tab.agent, tab.local_client)


def reports_status(tab: Tab) -> bool:
    """Whether the tab's tool reports its state with OSC 7501. OpenCode and Aider do
    not, so `quiet.py` stands in for them."""
    return tab.agent != LOCAL or tab.local_client == CLAUDE_CLIENT


def trust_agent(agent: str, client: str | None) -> str:
    """Whose trust record says whether this kind of tab will ask before starting."""
    return CLAUDE if runs_claude(agent, client) else agent


def app_cuts_worktree(tab: Tab) -> bool:
    """Whether this app must cut the tab's worktree before it starts: OpenCode, Aider and
    other local tools have no `--worktree` of their own. Claude and Codex cut theirs. A
    tree that was cut and has since been removed is cut afresh, as `claude -w` does."""
    if tab.agent != LOCAL or speaks_claude(tab) or not tab.worktree:
        return False
    return not (tab.cwd and folder_stands(Path(tab.cwd)))


def local_worktree_name() -> str:
    """A new local worktree's name: never one already used, as `claude -w`'s never is."""
    return f"local-{uuid.uuid4().hex[:8]}"


def new_session_id(agent: str, client: str | None = None) -> str | None:
    """The session id a new tab fixes before its agent starts, so it can resume it and
    read its folder back. Codex chooses its own, found later from its rollout; OpenCode
    and Aider name no session, and resume their folder's last one (`local_launch`)."""
    return str(uuid.uuid4()) if runs_claude(agent, client) else None


def claude_transcript(claude_home: Path, session_id: str) -> Path | None:
    """Claude writes the transcript on the first message, so a tab closed before one
    has nothing to resume. Found by name, as the directory encodes the cwd."""
    return next(iter((claude_home / "projects").glob(f"*/{session_id}.jsonl")), None)


def claude_session_exists(claude_home: Path, session_id: str) -> bool:
    return claude_transcript(claude_home, session_id) is not None


def claude_session_tree(claude_home: Path, session_id: str) -> str | None:
    """The folder a Claude session works in, read from its transcript: the worktree
    `claude -w` named for itself, wherever the session was started. Its
    `worktree-state` record and first `cwd` come within the opening lines."""
    transcript = claude_transcript(claude_home, session_id)
    if transcript is None:
        return None
    try:
        with transcript.open(encoding="utf-8") as lines:
            for line in itertools.islice(lines, TRANSCRIPT_LINES_TO_READ):
                tree = _record_tree(line)
                if tree:
                    return tree
    except (OSError, UnicodeDecodeError):
        return None
    return None


def _record_tree(line: str) -> str | None:
    """The folder one transcript line names, if it names one."""
    try:
        record = json.loads(line)
    except ValueError:
        return None
    if not isinstance(record, dict):
        return None
    worktree = record.get("worktreeSession")
    if isinstance(worktree, dict) and isinstance(worktree.get("worktreePath"), str):
        return worktree["worktreePath"]
    cwd = record.get("cwd")
    return cwd if isinstance(cwd, str) else None


def tab_tree(tab: Tab) -> Path:
    """The folder a tab's agent works in: where its branch and ship intent are. A new
    worktree's is the project's until the agent's own record says where it went."""
    return Path(tab.cwd) if tab.cwd else Path(tab.project_path)


def claude_command(tab: Tab, settings: Settings) -> list[str]:
    """Claude Code, and for a local tab the settings profile that points it at the
    router. The profile sets only Claude Code's own environment, so its transcripts,
    trust and resume are those of any Claude session."""
    if tab.agent == LOCAL:
        profile = settings.local_clients_dir / CLAUDE_PROFILE
        return [settings.claude_command, "--settings", str(profile)]
    return [settings.claude_command]


def claude_launch(tab: Tab, settings: Settings, prompt: str | None = None) -> Launch:
    """Resume the tab's session if it has one, otherwise start it. Claude names a new
    worktree itself, as it does from any terminal. `prompt`, if given, is the resumed
    session's next message; a session not yet begun has nothing to go on with."""
    command = claude_command(tab, settings)
    session_id = tab.session_id or str(uuid.uuid4())
    if claude_session_exists(settings.claude_home, session_id):
        # `-w` would be taken as a request for a checkout, so resume from inside it.
        tree = tab.cwd or claude_session_tree(settings.claude_home, session_id)
        cwd = tree if tree and folder_stands(Path(tree)) else tab.project_path
        argv = [*command, "--resume", session_id]
        return Launch(cwd, [*argv, prompt] if prompt else argv, resumes=True)
    args = [*command, "--session-id", session_id]
    if tab.cwd and folder_stands(Path(tab.cwd)):
        # Its tree exists already: a PR's, or one a tab closed before its first message.
        return Launch(tab.cwd, args)
    if tab.worktree:
        return Launch(tab.project_path, [*args, "--worktree"], makes_worktree=True)
    return Launch(tab.project_path, args)


def claude_trust_launch(tab: Tab, settings: Settings) -> Launch:
    """Plain Claude, for its trust screen alone: it has no other way to be asked, and no
    conversation starts here, so the session the tab was given is left for the real start.

    On the classic renderer, as it is ended the moment the screen is answered. Claude Code
    2.1.352 counts a fullscreen launch that dies within ten seconds of starting as a crash
    of its fullscreen renderer, starts the machine's next launch on the classic renderer
    -- the real start this one makes way for -- and turns fullscreen off for good after
    repeated ones."""
    return Launch(tab.project_path, claude_command(tab, settings), env=CLASSIC_RENDERER)


def codex_launch(tab: Tab, settings: Settings) -> Launch:
    """Resume the tab's session if it has one, otherwise start it."""
    if tab.session_id:
        cwd = tab.cwd if tab.cwd and folder_stands(Path(tab.cwd)) else tab.project_path
        return Launch(cwd, [settings.codex_command, "resume", tab.session_id], resumes=True)
    args = [settings.codex_command]
    if tab.worktree:
        args.append("--worktree")
    return Launch(tab.project_path, args, makes_worktree=tab.worktree)


def command_line(line: str) -> list[str]:
    """A command line as typed at a Windows prompt, split into its arguments: spaces
    separate them, and double quotes keep a path with spaces whole."""
    try:
        parts = shlex.split(line, posix=False)
    except ValueError:
        parts = line.split()
    return [part[1:-1] if len(part) > 1 and part[0] == part[-1] == '"' else part for part in parts]


def _if_present(flag: str, path: Path) -> list[str]:
    """`flag path`, when offline-ai has put that config there. Without it the tool reads
    its own config from its usual place, where offline-ai's installer copies one."""
    return [flag, str(path)] if path.is_file() else []


def continues_in_its_tree(tab: Tab) -> bool:
    """Whether an OpenCode or Aider tab has a conversation to take up again. Neither says
    which session a tab began, so what resumes is its folder's last one (`opencode.py`,
    `--restore-chat-history`), and only a tab in a worktree of its own can: in a shared
    folder two tabs would trade conversations. `updated_at` is set once the user has set
    the tool going, so a tree where nothing was ever sent starts afresh."""
    tree_is_its_own = tab.worktree and bool(tab.cwd) and folder_stands(Path(str(tab.cwd)))
    return tree_is_its_own and tab.updated_at is not None


def local_launch(tab: Tab, settings: Settings, prompt: str | None = None) -> Launch:
    """A local tab's start. Claude Code with the profile resumes like a Claude tab.
    OpenCode and Aider resume in a worktree of their own (`continues_in_its_tree`) and
    start afresh anywhere else; another command is run as written, every time."""
    client = tab.local_client or CLAUDE_CLIENT
    if client == CLAUDE_CLIENT:
        return claude_launch(tab, settings, prompt)
    cwd = tab.cwd if tab.cwd and folder_stands(Path(tab.cwd)) else tab.project_path
    configs = settings.local_clients_dir
    resumes = continues_in_its_tree(tab)
    if client == OPENCODE_CLIENT:
        config = configs / OPENCODE_CONFIG
        env = {"OPENCODE_CONFIG": str(config)} if config.is_file() else {}
        session = opencode.resume_arguments(settings.opencode_database, cwd) if resumes else []
        argv = [settings.opencode_command, *session]
        return Launch(cwd, argv, resumes=bool(session), env=env)
    if client == AIDER_CLIENT:
        argv = [
            settings.aider_command,
            *_if_present("--config", configs / AIDER_CONFIG),
            *_if_present("--model-metadata-file", configs / AIDER_METADATA),
            *(["--restore-chat-history"] if resumes else []),
        ]
        return Launch(cwd, argv, resumes=resumes)
    return Launch(cwd, command_line(client))


def launch_for(tab: Tab, settings: Settings, prompt: str | None = None) -> Launch:
    """The start for this tab's agent. Only Claude Code takes a `prompt`."""
    if tab.agent == CLAUDE:
        return claude_launch(tab, settings, prompt)
    if tab.agent == LOCAL:
        return local_launch(tab, settings, prompt)
    return codex_launch(tab, settings)


def powershell_quote(argument: str) -> str:
    """A single-quoted PowerShell literal, in which only `'` needs doubling."""
    return "'" + argument.replace("'", "''") + "'"


def shell_argv(shell: str, argv: list[str]) -> list[str]:
    """PowerShell running `argv` and staying open. Encoded, because the command crosses
    Windows' argument quoting and PowerShell's parser, and a path can upset either.

    It reports `clear` itself once the agent returns: Codex never does, and an agent
    that fails to start or dies cannot, so the tab would claim it was still running."""
    line = "& " + " ".join(powershell_quote(argument) for argument in argv)
    line += f"; [Console]::Write({AGENT_RETURNED})"
    encoded = base64.b64encode(line.encode("utf-16-le")).decode("ascii")
    return [shell, "-NoLogo", "-NoExit", "-EncodedCommand", encoded]


def agent_env(inherited: Mapping[str, str]) -> dict[str, str]:
    """A tab's environment: the app's, minus what belonged to whatever launched it."""
    env = {
        key: value
        for key, value in inherited.items()
        if key not in INHERITED_ENV_TO_DROP and not key.startswith(INHERITED_PREFIXES_TO_DROP)
    }
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"
    return env
