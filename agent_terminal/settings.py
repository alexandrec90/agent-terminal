"""Runtime configuration. Every field is an `AGENT_TERMINAL_*` environment variable."""

from __future__ import annotations

import os
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_data_dir() -> Path:
    """Where the session file and app log live: per-user, outside any checkout."""
    base = os.environ.get("LOCALAPPDATA")
    return (Path(base) if base else Path.home() / ".local" / "share") / "AgentTerminal"


def default_claude_home() -> Path:
    """Claude Code's data directory, honouring its own override."""
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(override) if override else Path.home() / ".claude"


def default_codex_home() -> Path:
    """Codex's data directory, honouring its own override."""
    override = os.environ.get("CODEX_HOME")
    return Path(override) if override else Path.home() / ".codex"


def default_claude_config_file() -> Path:
    """Where Claude Code records what it trusts, which sits outside its data directory
    unless that was moved."""
    override = os.environ.get("CLAUDE_CONFIG_DIR")
    return (Path(override) if override else Path.home()) / ".claude.json"


def default_local_clients_dir() -> Path:
    """Where offline-ai puts each coding tool's ready config, honouring its own override."""
    override = os.environ.get("OFFLINE_AI_HOME")
    return (Path(override) if override else Path("C:/offline-ai")) / "clients"


def default_opencode_database() -> Path:
    """OpenCode's record of its sessions. It follows the XDG folders on Windows too."""
    base = os.environ.get("XDG_DATA_HOME")
    return (Path(base) if base else Path.home() / ".local" / "share") / "opencode" / "opencode.db"


class Settings(BaseSettings):
    """The paths and commands the app runs against."""

    model_config = SettingsConfigDict(env_prefix="AGENT_TERMINAL_")

    projects_root: Path = Field(default_factory=lambda: Path.home() / "vs-code")
    data_dir: Path = Field(default_factory=default_data_dir)
    claude_home: Path = Field(default_factory=default_claude_home)
    claude_config_file: Path = Field(default_factory=default_claude_config_file)
    codex_home: Path = Field(default_factory=default_codex_home)
    shell: str = "pwsh"
    claude_command: str = "claude"
    codex_command: str = "codex"
    gh_command: str = "gh"
    # What a local tab runs against the user's own models (`local_models.py`): "claude"
    # (Claude Code with offline-ai's settings profile), "opencode", "aider", or any other
    # command line, run as written. A tab keeps the choice it was opened with.
    local_client: str = "claude"
    opencode_command: str = "opencode"
    # Read, never written, for the session a returning tab takes up (`opencode.py`).
    opencode_database: Path = Field(default_factory=default_opencode_database)
    aider_command: str = "aider"
    # offline-ai's per-tool configs: `claude-code/settings.json`, `opencode/opencode.json`,
    # `aider/.aider.conf.yml`. Which model, server or provider answers is theirs to say.
    local_clients_dir: Path = Field(default_factory=default_local_clients_dir)
    # The failover router every client PC runs, and the endpoint coding tools use.
    local_router_url: str = "http://127.0.0.1:8090"
    local_endpoint: str = "chat"
    # How long the probe through the router may take: it tries every backend in turn.
    local_probe_seconds: float = 30.0
    # How often a local tab whose models are down asks again.
    local_retry_seconds: float = 15.0
    # For a local tool that reports no state: output quiet this long after a turn
    # began means the turn is over (`quiet.py`).
    local_quiet_seconds: float = 5.0
    # devkit's checkout, whose `logs/` hold its local test tiers' results. Beside the
    # projects unless said otherwise.
    devkit_dir: Path | None = None
    # offline-ai's checkout, whose `serve.py` turns the local model on and off
    # (`model_power.py`). Beside the projects unless said otherwise.
    offline_ai_dir: Path | None = None
    # The Python that runs devkit's and offline-ai's scripts, such as `new-project.py`: the
    # one on PATH, as devkit's own tasks use, never this app's virtualenv.
    python_command: str = "python"
    # GitHub moves slowly here: the fix pass runs every half hour. A poll of `gh` per
    # repository a minute is 700-odd requests an hour across a dozen, of 5000 allowed.
    pr_poll_seconds: float = 60.0
    # Keep the tabs' processes in the session host (`host.py`), so a restart or an update
    # leaves them running. Off, they live and die with the window, as the tests need.
    session_host: bool = True
    # How long the host keeps processes with no app connected before ending them.
    host_orphan_seconds: float = 3600.0
    # How long a Claude tab sits idle and out of view before its process is ended, to be
    # resumed when the tab is next shown. 0 never does.
    sleep_after_seconds: float = 900.0
    # Type "continue" into a Claude tab stopped by its usage limit once the limit resets.
    # Off, the tab still shows when it resets.
    resume_after_limit: bool = True
    # Where Claude's plan limits are asked for, as Claude Code's `/usage` asks (`usage.py`).
    usage_url: str = "https://api.anthropic.com/api/oauth/usage"
    # How often to ask. The weekly meters move slowly; the 5-hour one moves by the minute.
    usage_poll_seconds: float = 120.0
    # The branch the app's own checkout updates from, on `origin`.
    update_branch: str = "main"
    # How often to ask `origin` whether there is an update. A fetch each time.
    update_check_seconds: float = 1800.0
    # Where this PC's sessions are left for the user's others (`carry_store.py`): the SSH
    # name of one that is always on, or a folder. Empty, `sync-host.txt` in the data
    # directory names it, which an app started from anywhere reads; without either,
    # nothing leaves this PC.
    sync_host: str = ""
    # WebView2's DevTools port, which the e2e driver attaches to. Handed to pywebview
    # rather than left to `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`, which the hosted
    # Windows runner's WebView2 never opened a port for. None opens none.
    debug_port: int | None = None

    @property
    def devkit_root(self) -> Path:
        return self.devkit_dir or self.projects_root / "devkit"

    @property
    def offline_ai_root(self) -> Path:
        return self.offline_ai_dir or self.projects_root / "offline-ai"

    @property
    def state_file(self) -> Path:
        return self.data_dir / "state.json"

    @property
    def sync_store(self) -> str:
        """Where sessions are left for the user's other PCs, or "" for nowhere."""
        if self.sync_host:
            return self.sync_host
        try:
            return (self.data_dir / "sync-host.txt").read_text(encoding="utf-8-sig").strip()
        except OSError:
            return ""

    @property
    def carry_file(self) -> Path:
        """What this PC last saved or took of each session (`carry_sync.py`)."""
        return self.data_dir / "carry.json"

    @property
    def carry_closing_file(self) -> Path:
        """The tabs PCs asked each other to close (`carry_closing.py`)."""
        return self.data_dir / "carry-closing.json"

    @property
    def local_sessions_file(self) -> Path:
        """The Claude Code sessions local tabs started (`local_sessions.py`)."""
        return self.data_dir / "local-sessions.json"

    @property
    def log_file(self) -> Path:
        return self.data_dir / "agent-terminal.log"

    @property
    def lock_file(self) -> Path:
        return self.data_dir / "agent-terminal.lock"

    @property
    def pid_file(self) -> Path:
        """The running app's pid, for whatever has to find its window."""
        return self.data_dir / "agent-terminal.pid"

    @property
    def created_prs_file(self) -> Path:
        """Every PR the user opened, so only the latest are asked of GitHub."""
        return self.data_dir / "created-prs.json"

    @property
    def host_address_file(self) -> Path:
        """Where a host from before hosts were named by their build published itself."""
        return self.data_dir / "host.json"

    def host_address_file_for(self, build: str) -> Path:
        """Where the host of one build publishes its address. A host per build, so an
        update starts a new one beside the old instead of waiting for it to end."""
        return self.data_dir / f"host-{build}.json"

    def host_lock_file_for(self, build: str) -> Path:
        return self.data_dir / f"host-{build}.lock"

    def host_address_files(self) -> list[Path]:
        """Every published host address, of whichever build."""
        return sorted(self.data_dir.glob("host*.json"))

    @property
    def host_log_file(self) -> Path:
        return self.data_dir / "host.log"

    @property
    def update_result_file(self) -> Path:
        """How the last update went, for the app it started to show."""
        return self.data_dir / "update-result.json"

    @property
    def update_log_file(self) -> Path:
        """Everything git and uv said during the last update."""
        return self.data_dir / "update.log"
