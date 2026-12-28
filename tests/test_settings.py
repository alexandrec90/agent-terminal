from pathlib import Path

from agent_terminal import settings as module
from agent_terminal.settings import Settings


def test_defaults_point_at_vs_code_and_powershell(monkeypatch):
    monkeypatch.delenv("AGENT_TERMINAL_PROJECTS_ROOT", raising=False)
    monkeypatch.delenv("AGENT_TERMINAL_SHELL", raising=False)
    settings = Settings()
    assert settings.projects_root == Path.home() / "vs-code"
    assert settings.shell == "pwsh"


def test_claude_records_trust_beside_the_home_directory_by_default(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    assert module.default_claude_config_file() == Path.home() / ".claude.json"


def test_a_moved_claude_directory_moves_its_trust_record_too(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    assert module.default_claude_config_file() == tmp_path / ".claude.json"


def test_tabs_sleep_after_a_quarter_of_an_hour_by_default(monkeypatch):
    monkeypatch.delenv("AGENT_TERMINAL_SLEEP_AFTER_SECONDS", raising=False)
    assert Settings().sleep_after_seconds == 15 * 60


def test_local_tabs_default_to_offline_ais_store_and_router(monkeypatch):
    for name in (
        "OFFLINE_AI_HOME",
        "AGENT_TERMINAL_LOCAL_CLIENTS_DIR",
        "AGENT_TERMINAL_LOCAL_CLIENT",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("AGENT_TERMINAL_LOCAL_ROUTER_URL", raising=False)
    settings = Settings()
    assert settings.local_clients_dir == Path("C:/offline-ai") / "clients"
    assert settings.local_client == "claude"
    assert settings.local_router_url == "http://127.0.0.1:8090"
    assert settings.local_endpoint == "chat"


def test_a_moved_offline_ai_store_moves_its_clients_too(monkeypatch, tmp_path):
    monkeypatch.setenv("OFFLINE_AI_HOME", str(tmp_path))
    assert module.default_local_clients_dir() == tmp_path / "clients"


def test_opencodes_record_follows_the_xdg_folders(monkeypatch, tmp_path):
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    home = Path.home() / ".local" / "share" / "opencode" / "opencode.db"
    assert module.default_opencode_database() == home
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    assert module.default_opencode_database() == tmp_path / "opencode" / "opencode.db"


def test_the_local_tool_is_chosen_in_the_environment(monkeypatch):
    monkeypatch.setenv("AGENT_TERMINAL_LOCAL_CLIENT", "opencode")
    monkeypatch.setenv("AGENT_TERMINAL_LOCAL_ROUTER_URL", "http://127.0.0.1:9999")
    settings = Settings()
    assert settings.local_client == "opencode"
    assert settings.local_router_url == "http://127.0.0.1:9999"


def test_environment_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("AGENT_TERMINAL_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("AGENT_TERMINAL_CLAUDE_COMMAND", "fake")
    settings = Settings()
    assert settings.data_dir == tmp_path
    assert settings.claude_command == "fake"


def test_devkit_is_beside_the_projects_unless_said_otherwise(tmp_path):
    assert Settings(projects_root=tmp_path).devkit_root == tmp_path / "devkit"
    assert Settings(devkit_dir=tmp_path / "other").devkit_root == tmp_path / "other"


def test_offline_ai_is_beside_the_projects_unless_said_otherwise(monkeypatch, tmp_path):
    monkeypatch.delenv("AGENT_TERMINAL_OFFLINE_AI_DIR", raising=False)
    assert Settings(projects_root=tmp_path).offline_ai_root == tmp_path / "offline-ai"
    assert Settings(offline_ai_dir=tmp_path / "other").offline_ai_root == tmp_path / "other"


def test_files_live_in_the_data_dir(tmp_path):
    settings = Settings(data_dir=tmp_path)
    assert settings.state_file.parent == tmp_path
    assert settings.log_file.parent == tmp_path
    assert settings.lock_file.parent == tmp_path
    for path in (
        settings.pid_file,
        settings.host_address_file,
        settings.host_address_file_for("b1"),
        settings.host_lock_file_for("b1"),
        settings.host_log_file,
        settings.update_result_file,
        settings.update_log_file,
    ):
        assert path.parent == tmp_path
    assert settings.host_lock_file_for("b1") != settings.lock_file


def test_each_host_build_publishes_apart_and_every_one_is_found(tmp_path):
    settings = Settings(data_dir=tmp_path / "data")
    assert settings.host_address_files() == [], "no data directory yet"
    assert settings.host_address_file_for("b1") != settings.host_address_file_for("b2")
    assert settings.host_lock_file_for("b1") != settings.host_lock_file_for("b2")
    settings.data_dir.mkdir()
    for path in (
        settings.host_address_file,
        settings.host_address_file_for("b1"),
        settings.data_dir / "host-b2.tmp",
        settings.data_dir / "state.json",
    ):
        path.write_text("{}", encoding="utf-8")
    assert settings.host_address_files() == [
        settings.host_address_file_for("b1"),
        settings.host_address_file,
    ]


def test_the_session_host_is_on_by_default(monkeypatch):
    monkeypatch.delenv("AGENT_TERMINAL_SESSION_HOST", raising=False)
    settings = Settings()
    assert settings.session_host is True
    assert settings.update_branch == "main"


def test_data_dir_prefers_local_app_data(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert module.default_data_dir() == tmp_path / "AgentTerminal"


def test_data_dir_without_local_app_data(monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    assert module.default_data_dir().name == "AgentTerminal"


def test_agent_homes_honour_their_own_overrides(monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "c"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "x"))
    assert module.default_claude_home() == tmp_path / "c"
    assert module.default_codex_home() == tmp_path / "x"


def test_agent_homes_default_to_the_user_directory(monkeypatch):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    assert module.default_claude_home() == Path.home() / ".claude"
    assert module.default_codex_home() == Path.home() / ".codex"
