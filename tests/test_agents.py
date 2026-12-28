import base64
import contextlib
import json
import sqlite3
from pathlib import Path

import pytest

from agent_terminal import agents
from agent_terminal.agents import CLAUDE, CLAUDE_CLIENT, CODEX, LOCAL
from agent_terminal.attention import SHELL_RETURNED
from agent_terminal.settings import Settings
from agent_terminal.store import Tab


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        projects_root=tmp_path / "projects",
        data_dir=tmp_path / "data",
        claude_home=tmp_path / "claude",
        codex_home=tmp_path / "codex",
        # Never the machine's own: offline-ai installs its configs there on a real PC.
        local_clients_dir=tmp_path / "no-clients",
        opencode_database=tmp_path / "opencode.db",
    )


def opencode_sessions(settings: Settings, *rows: tuple[str, str, int]) -> None:
    """OpenCode's record, holding `(id, folder, last used)`: its columns that are read."""
    with contextlib.closing(sqlite3.connect(settings.opencode_database)) as database, database:
        database.execute(
            "CREATE TABLE session (id, directory, parent_id, time_updated, time_archived)"
        )
        database.executemany("INSERT INTO session VALUES (?, ?, NULL, ?, NULL)", rows)


def make_tab(tmp_path: Path, agent: str, **fields) -> Tab:
    defaults = {"project": "demo", "project_path": str(tmp_path / "demo"), "created_at": 0.0}
    return Tab(id="t", agent=agent, **{**defaults, **fields})


def write_claude_session(settings: Settings, session_id: str, *records: dict) -> Path:
    directory = settings.claude_home / "projects" / "C--some-encoded-path"
    directory.mkdir(parents=True)
    transcript = directory / f"{session_id}.jsonl"
    lines = [json.dumps(record) for record in records] or ["{}"]
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return transcript


def worktree_state(path: str) -> dict:
    """The record `claude -w` writes, as Claude Code wrote it for a real session."""
    return {
        "type": "worktree-state",
        "worktreeSession": {
            "originalCwd": "C:\\repo",
            "worktreePath": path,
            "worktreeName": Path(path).name,
            "worktreeBranch": f"worktree-{Path(path).name}",
        },
        "sessionId": "abc",
    }


class TestTabTree:
    def test_a_plain_tab_works_in_its_folder(self, tmp_path):
        tab = make_tab(tmp_path, CLAUDE)
        assert agents.tab_tree(tab) == Path(tab.project_path)

    def test_a_new_worktree_is_the_projects_until_found(self, tmp_path):
        tab = make_tab(tmp_path, CLAUDE, worktree=True)
        assert agents.tab_tree(tab) == Path(tab.project_path)

    def test_a_recorded_folder_outranks_the_project(self, tmp_path):
        tab = make_tab(tmp_path, CODEX, worktree=True, cwd=str(tmp_path / "managed"))
        assert agents.tab_tree(tab) == tmp_path / "managed"


class TestClaudeSessionTree:
    def test_absent_before_a_first_message(self, settings):
        assert agents.claude_session_tree(settings.claude_home, "abc") is None

    def test_the_worktree_claude_named_for_itself(self, settings):
        records = [{"type": "mode"}, worktree_state("C:\\repo\\.claude\\worktrees\\calm-otter")]
        records.append({"type": "user", "cwd": "C:\\elsewhere"})
        write_claude_session(settings, "abc", *records)
        found = agents.claude_session_tree(settings.claude_home, "abc")
        assert found == "C:\\repo\\.claude\\worktrees\\calm-otter"

    def test_a_session_without_a_worktree_gives_its_cwd(self, settings):
        records = [{"type": "file-history-snapshot"}, {"type": "user", "cwd": "C:\\repo"}]
        write_claude_session(settings, "abc", *records)
        assert agents.claude_session_tree(settings.claude_home, "abc") == "C:\\repo"

    def test_a_cleared_worktree_state_is_passed_over(self, settings):
        cleared = {"type": "worktree-state", "worktreeSession": None}
        write_claude_session(settings, "abc", cleared, {"type": "user", "cwd": "C:\\repo"})
        assert agents.claude_session_tree(settings.claude_home, "abc") == "C:\\repo"

    def test_unreadable_lines_are_skipped(self, settings):
        transcript = write_claude_session(settings, "abc")
        transcript.write_text('not json\n[1]\n{"cwd": 3}\n{"cwd": "C:\\\\repo"}\n')
        assert agents.claude_session_tree(settings.claude_home, "abc") == "C:\\repo"

    def test_a_transcript_naming_no_folder_gives_none(self, settings):
        write_claude_session(settings, "abc", {"type": "mode"})
        assert agents.claude_session_tree(settings.claude_home, "abc") is None

    def test_only_the_opening_lines_are_read(self, settings):
        filler = [{"type": "mode"}] * agents.TRANSCRIPT_LINES_TO_READ
        write_claude_session(settings, "abc", *filler, {"cwd": "C:\\late"})
        assert agents.claude_session_tree(settings.claude_home, "abc") is None

    def test_a_transcript_not_in_utf8_gives_none(self, settings):
        transcript = write_claude_session(settings, "abc")
        transcript.write_bytes(b'{"cwd": "\xff"}\n')
        assert agents.claude_session_tree(settings.claude_home, "abc") is None


class TestTrustLaunch:
    def test_runs_claude_alone_where_the_worktree_will_be_made_from(self, tmp_path, settings):
        tab = make_tab(tmp_path, CLAUDE, worktree=True, session_id="abc")
        launch = agents.claude_trust_launch(tab, settings)
        assert (launch.cwd, launch.argv) == (tab.project_path, ["claude"])

    def test_draws_on_the_classic_renderer_alone(self, tmp_path, settings):
        """Ended at the answer, a fullscreen one would count as a crash of Claude's renderer
        and send the machine's next Claude start classic."""
        tab = make_tab(tmp_path, CLAUDE, worktree=True, session_id="abc")
        launch = agents.claude_trust_launch(tab, settings)
        assert dict(launch.env) == {"CLAUDE_CODE_DISABLE_ALTERNATE_SCREEN": "1"}

    def test_every_other_start_sets_nothing_of_its_own(self, tmp_path, settings):
        tab = make_tab(tmp_path, CLAUDE, worktree=True, session_id="abc")
        assert agents.claude_launch(tab, settings).env == {}
        assert agents.codex_launch(make_tab(tmp_path, CODEX), settings).env == {}


class TestResumeFlag:
    def test_a_new_session_may_be_asked_for_trust(self, tmp_path, settings):
        assert not agents.claude_launch(make_tab(tmp_path, CLAUDE), settings).resumes

    def test_a_resumed_session_has_been_trusted_already(self, tmp_path, settings):
        write_claude_session(settings, "abc")
        tab = make_tab(tmp_path, CLAUDE, session_id="abc")
        assert agents.claude_launch(tab, settings).resumes

    def test_a_prs_session_resumes_in_its_recorded_tree(self, tmp_path, settings):
        write_claude_session(settings, "abc")
        tab = make_tab(tmp_path, CLAUDE, session_id="abc", cwd=str(tmp_path))
        assert agents.claude_launch(tab, settings).cwd == str(tmp_path)


class TestNewSessionId:
    def test_claude_fixes_its_session_up_front(self):
        first = agents.new_session_id(CLAUDE)
        assert first and first != agents.new_session_id(CLAUDE)

    def test_codex_chooses_for_itself(self):
        assert agents.new_session_id(CODEX) is None


class TestClaudeSessionExists:
    def test_found_under_any_project_directory(self, settings):
        write_claude_session(settings, "abc")
        assert agents.claude_session_exists(settings.claude_home, "abc")

    def test_absent_before_a_first_message(self, settings):
        assert not agents.claude_session_exists(settings.claude_home, "abc")


class TestClaudeTranscript:
    def test_the_file_whichever_folder_it_was_filed_under(self, settings):
        written = write_claude_session(settings, "abc")
        assert agents.claude_transcript(settings.claude_home, "abc") == written

    def test_none_before_a_first_message(self, settings):
        assert agents.claude_transcript(settings.claude_home, "abc") is None


class TestClaudeLaunch:
    def test_a_new_session_fixes_its_id(self, tmp_path, settings):
        tab = make_tab(tmp_path, CLAUDE, session_id="abc")
        launch = agents.claude_launch(tab, settings)
        assert launch == agents.Launch(tab.project_path, ["claude", "--session-id", "abc"])

    def test_a_new_worktree_session_lets_claude_name_it(self, tmp_path, settings):
        tab = make_tab(tmp_path, CLAUDE, session_id="abc", worktree=True)
        launch = agents.claude_launch(tab, settings)
        assert launch.cwd == tab.project_path
        assert launch.argv == ["claude", "--session-id", "abc", "--worktree"]
        assert launch.makes_worktree

    def test_a_plain_session_makes_no_worktree(self, tmp_path, settings):
        tab = make_tab(tmp_path, CLAUDE, session_id="abc")
        assert not agents.claude_launch(tab, settings).makes_worktree

    def test_a_tree_that_exists_already_is_started_in_not_cut_again(self, tmp_path, settings):
        tree = tmp_path / "demo" / ".claude" / "worktrees" / "calm-otter"
        tree.mkdir(parents=True)
        (tree / ".git").write_text("gitdir: elsewhere")
        tab = make_tab(tmp_path, CLAUDE, session_id="abc", worktree=True, cwd=str(tree))
        launch = agents.claude_launch(tab, settings)
        assert launch == agents.Launch(str(tree), ["claude", "--session-id", "abc"])

    def test_the_folder_windows_kept_of_a_removed_tree_is_not_started_in(self, tmp_path, settings):
        # Empty, inside the main checkout: whatever ran there would change that instead.
        kept = tmp_path / "demo" / ".claude" / "worktrees" / "calm-otter"
        kept.mkdir(parents=True)
        fields = {"worktree": True, "cwd": str(kept), "updated_at": 5.0}
        write_claude_session(settings, "begun")
        claude = make_tab(tmp_path, CLAUDE, session_id="begun", **fields)
        codex = make_tab(tmp_path, CODEX, session_id="abc", **fields)
        aider = local_tab(tmp_path, "aider", **fields)
        for tab in (claude, codex, aider):
            assert agents.launch_for(tab, settings).cwd == tab.project_path
        assert agents.app_cuts_worktree(aider)
        assert not agents.continues_in_its_tree(aider)

    def test_a_removed_tree_is_cut_afresh(self, tmp_path, settings):
        gone = str(tmp_path / "gone")
        tab = make_tab(tmp_path, CLAUDE, session_id="abc", worktree=True, cwd=gone)
        launch = agents.claude_launch(tab, settings)
        assert launch.cwd == tab.project_path
        assert launch.argv[-1] == "--worktree"

    def test_a_session_with_a_transcript_resumes(self, tmp_path, settings):
        write_claude_session(settings, "abc")
        tab = make_tab(tmp_path, CLAUDE, session_id="abc")
        assert agents.claude_launch(tab, settings).argv == ["claude", "--resume", "abc"]

    def test_a_worktree_session_resumes_inside_the_worktree(self, tmp_path, settings):
        worktree = tmp_path / "demo" / ".claude" / "worktrees" / "calm-otter"
        worktree.mkdir(parents=True)
        (worktree / ".git").write_text("gitdir: elsewhere")
        write_claude_session(settings, "abc")
        tab = make_tab(tmp_path, CLAUDE, session_id="abc", worktree=True, cwd=str(worktree))
        launch = agents.claude_launch(tab, settings)
        assert launch.cwd == str(worktree)
        assert "--worktree" not in launch.argv

    def test_a_worktree_not_yet_recorded_is_read_from_the_transcript(self, tmp_path, settings):
        # Named by Claude, here or in another terminal: the transcript is what says where.
        worktree = tmp_path / "elsewhere" / "calm-otter"
        worktree.mkdir(parents=True)
        write_claude_session(settings, "abc", worktree_state(str(worktree)))
        tab = make_tab(tmp_path, CLAUDE, session_id="abc", worktree=True)
        assert agents.claude_launch(tab, settings).cwd == str(worktree)

    def test_a_removed_worktree_falls_back_to_the_project(self, tmp_path, settings):
        write_claude_session(settings, "abc", worktree_state(str(tmp_path / "gone")))
        tab = make_tab(tmp_path, CLAUDE, session_id="abc", worktree=True)
        launch = agents.claude_launch(tab, settings)
        assert launch.cwd == tab.project_path

    def test_a_resumed_session_can_be_given_its_next_message(self, tmp_path, settings):
        write_claude_session(settings, "abc")
        tab = make_tab(tmp_path, CLAUDE, session_id="abc")
        launch = agents.claude_launch(tab, settings, "continue")
        assert launch.argv == ["claude", "--resume", "abc", "continue"]

    def test_a_session_not_yet_begun_takes_no_message(self, tmp_path, settings):
        tab = make_tab(tmp_path, CLAUDE, session_id="abc")
        assert "continue" not in agents.claude_launch(tab, settings, "continue").argv

    def test_a_tab_closed_before_its_first_message_starts_again(self, tmp_path, settings):
        # Claude refuses `--resume` for an id with no transcript.
        tab = make_tab(tmp_path, CLAUDE, session_id="abc")
        assert "--resume" not in agents.claude_launch(tab, settings).argv

    def test_a_record_with_no_session_gets_one(self, tmp_path, settings):
        argv = agents.claude_launch(make_tab(tmp_path, CLAUDE), settings).argv
        assert argv[1] == "--session-id"


class TestCodexLaunch:
    def test_a_new_session(self, tmp_path, settings):
        tab = make_tab(tmp_path, CODEX)
        assert agents.codex_launch(tab, settings).argv == ["codex"]

    def test_a_new_worktree_session(self, tmp_path, settings):
        tab = make_tab(tmp_path, CODEX, worktree=True)
        launch = agents.codex_launch(tab, settings)
        assert launch.argv == ["codex", "--worktree"]
        assert launch.makes_worktree

    def test_a_found_session_resumes_where_it_ran(self, tmp_path, settings):
        tab = make_tab(tmp_path, CODEX, session_id="abc", cwd=str(tmp_path), worktree=True)
        launch = agents.codex_launch(tab, settings)
        assert launch == agents.Launch(str(tmp_path), ["codex", "resume", "abc"], resumes=True)

    def test_a_removed_directory_falls_back_to_the_project(self, tmp_path, settings):
        tab = make_tab(tmp_path, CODEX, session_id="abc", cwd=str(tmp_path / "gone"))
        assert agents.codex_launch(tab, settings).cwd == tab.project_path


def test_launch_for_picks_by_agent(tmp_path, settings):
    assert agents.launch_for(make_tab(tmp_path, CODEX), settings).argv[0] == "codex"
    assert agents.launch_for(make_tab(tmp_path, CLAUDE), settings).argv[0] == "claude"


def test_launch_for_hands_claude_the_prompt_and_codex_none(tmp_path, settings):
    write_claude_session(settings, "abc")
    claude = make_tab(tmp_path, CLAUDE, session_id="abc")
    assert agents.launch_for(claude, settings, "continue").argv[-1] == "continue"
    codex = make_tab(tmp_path, CODEX, session_id="abc")
    assert agents.launch_for(codex, settings, "continue").argv == ["codex", "resume", "abc"]


def local_tab(tmp_path: Path, client: str | None = CLAUDE_CLIENT, **fields) -> Tab:
    return make_tab(tmp_path, LOCAL, local_client=client, **fields)


@pytest.fixture
def clients(settings: Settings) -> Path:
    """offline-ai's client configs, as `clients.py install` lays them out."""
    settings.local_clients_dir = settings.data_dir / "clients"
    return settings.local_clients_dir


def put(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}", encoding="utf-8")
    return path


class TestKinds:
    @pytest.mark.parametrize(
        ("agent", "client", "claude"),
        [
            (CLAUDE, None, True),
            (CODEX, None, False),
            (LOCAL, CLAUDE_CLIENT, True),
            (LOCAL, "opencode", False),
            (LOCAL, "aider", False),
            (LOCAL, "my-tool --flag", False),
        ],
    )
    def test_what_runs_claude_code_is_treated_as_claude(self, tmp_path, agent, client, claude):
        assert agents.runs_claude(agent, client) is claude
        tab = make_tab(tmp_path, agent, local_client=client)
        assert agents.speaks_claude(tab) is claude
        assert agents.trust_agent(agent, client) == (CLAUDE if claude else agent)
        assert (agents.new_session_id(agent, client) is not None) is claude

    def test_only_local_tools_but_claude_code_report_no_status(self, tmp_path):
        assert agents.reports_status(make_tab(tmp_path, CLAUDE))
        assert agents.reports_status(make_tab(tmp_path, CODEX))
        assert agents.reports_status(local_tab(tmp_path))
        assert not agents.reports_status(local_tab(tmp_path, "opencode"))
        assert not agents.reports_status(local_tab(tmp_path, "aider"))

    @pytest.mark.parametrize("client", ["opencode", "aider", "my-tool --x"])
    def test_the_app_cuts_the_worktree_a_local_tool_cannot(self, tmp_path, client):
        assert agents.app_cuts_worktree(local_tab(tmp_path, client, worktree=True))
        # Not without asking for one, and not twice.
        assert not agents.app_cuts_worktree(local_tab(tmp_path, client))
        cut = local_tab(tmp_path, client, worktree=True, cwd=str(tmp_path))
        assert not agents.app_cuts_worktree(cut)

    def test_a_cut_tree_since_removed_is_cut_afresh(self, tmp_path):
        gone = local_tab(tmp_path, "aider", worktree=True, cwd=str(tmp_path / "gone"))
        assert agents.app_cuts_worktree(gone)

    @pytest.mark.parametrize(
        "tab",
        [
            Tab(id="c", project="p", project_path="/p", agent=CLAUDE, created_at=0, worktree=True),
            Tab(id="x", project="p", project_path="/p", agent=CODEX, created_at=0, worktree=True),
            Tab(
                id="l",
                project="p",
                project_path="/p",
                agent=LOCAL,
                created_at=0,
                worktree=True,
                local_client=CLAUDE_CLIENT,
            ),
        ],
    )
    def test_claude_code_and_codex_cut_their_own(self, tab):
        assert not agents.app_cuts_worktree(tab)

    def test_each_local_worktree_has_a_name_of_its_own(self):
        first = agents.local_worktree_name()
        assert first.startswith("local-")
        assert first != agents.local_worktree_name()

    def test_local_is_a_kind_of_tab(self):
        assert LOCAL in agents.AGENTS


class TestLocalLaunch:
    def test_claude_code_starts_on_offline_ais_profile(self, tmp_path, settings, clients):
        tab = local_tab(tmp_path, session_id="abc")
        launch = agents.launch_for(tab, settings)
        profile = str(clients / "claude-code" / "settings.json")
        assert launch == agents.Launch(
            tab.project_path, ["claude", "--settings", profile, "--session-id", "abc"]
        )

    def test_a_tab_from_before_the_choice_runs_claude_code(self, tmp_path, settings, clients):
        tab = local_tab(tmp_path, None, session_id="abc")
        assert agents.launch_for(tab, settings).argv[1] == "--settings"

    def test_claude_code_resumes_its_session_on_the_profile(self, tmp_path, settings, clients):
        write_claude_session(settings, "abc")
        tab = local_tab(tmp_path, session_id="abc")
        launch = agents.launch_for(tab, settings, "continue")
        profile = str(clients / "claude-code" / "settings.json")
        assert launch.argv == ["claude", "--settings", profile, "--resume", "abc", "continue"]
        assert launch.resumes

    def test_claude_code_lets_claude_name_a_worktree(self, tmp_path, settings, clients):
        tab = local_tab(tmp_path, session_id="abc", worktree=True)
        launch = agents.launch_for(tab, settings)
        assert launch.argv[-1] == "--worktree"
        assert launch.makes_worktree

    def test_its_trust_screen_is_on_the_profile_too(self, tmp_path, settings, clients):
        launch = agents.claude_trust_launch(local_tab(tmp_path), settings)
        profile = str(clients / "claude-code" / "settings.json")
        assert launch.argv == ["claude", "--settings", profile]
        assert launch.env == agents.CLASSIC_RENDERER

    def test_a_plain_claude_tab_takes_no_profile(self, tmp_path, settings, clients):
        assert "--settings" not in agents.launch_for(make_tab(tmp_path, CLAUDE), settings).argv

    def test_opencode_reads_offline_ais_config(self, tmp_path, settings, clients):
        config = put(clients / "opencode" / "opencode.json")
        launch = agents.launch_for(local_tab(tmp_path, "opencode"), settings)
        assert launch.argv == ["opencode"]
        assert launch.env == {"OPENCODE_CONFIG": str(config)}
        assert not launch.resumes and not launch.makes_worktree

    def test_opencode_without_it_reads_its_own(self, tmp_path, settings, clients):
        launch = agents.launch_for(local_tab(tmp_path, "opencode"), settings)
        assert launch.env == {}

    def test_aider_reads_offline_ais_config_and_metadata(self, tmp_path, settings, clients):
        config = put(clients / "aider" / ".aider.conf.yml")
        metadata = put(clients / "aider" / ".aider.model.metadata.json")
        settings.aider_command = "C:/tools/aider.exe"
        launch = agents.launch_for(local_tab(tmp_path, "aider"), settings)
        assert launch.argv == [
            "C:/tools/aider.exe",
            "--config",
            str(config),
            "--model-metadata-file",
            str(metadata),
        ]

    def test_aider_without_them_reads_its_own(self, tmp_path, settings, clients):
        assert agents.launch_for(local_tab(tmp_path, "aider"), settings).argv == ["aider"]

    def test_tools_but_claude_code_start_afresh_in_a_shared_folder(
        self, tmp_path, settings, clients
    ):
        # Both resume "the folder's last session": in a shared one that is anyone's.
        tab = local_tab(tmp_path, "aider", cwd=str(tmp_path), updated_at=5.0)
        launch = agents.launch_for(tab, settings, "continue")
        assert launch == agents.Launch(str(tmp_path), ["aider"])

    def test_aider_resumes_its_own_worktrees_conversation(self, tmp_path, settings, clients):
        tab = local_tab(tmp_path, "aider", worktree=True, cwd=str(tmp_path), updated_at=5.0)
        launch = agents.launch_for(tab, settings)
        assert launch == agents.Launch(
            str(tmp_path), ["aider", "--restore-chat-history"], resumes=True
        )

    def test_opencode_resumes_its_own_worktrees_conversation(self, tmp_path, settings, clients):
        # OpenCode 1.19.6's `--continue` takes the repository's newest session, whichever
        # folder held it.
        opencode_sessions(settings, ("ses_own", str(tmp_path), 1), ("ses_main", "C:/repo", 2))
        tab = local_tab(tmp_path, "opencode", worktree=True, cwd=str(tmp_path), updated_at=5.0)
        launch = agents.launch_for(tab, settings)
        assert launch.argv == ["opencode", "--session", "ses_own"]
        assert launch.resumes

    def test_a_worktree_where_nothing_was_sent_starts_afresh(self, tmp_path, settings, clients):
        tab = local_tab(tmp_path, "opencode", worktree=True, cwd=str(tmp_path))
        assert agents.launch_for(tab, settings).argv == ["opencode"]

    def test_a_removed_worktree_has_nothing_to_resume(self, tmp_path, settings):
        gone = str(tmp_path / "gone")
        tab = local_tab(tmp_path, "aider", worktree=True, cwd=gone, updated_at=5.0)
        assert not agents.continues_in_its_tree(tab)

    def test_another_command_is_never_given_a_resume_flag(self, tmp_path, settings):
        tab = local_tab(tmp_path, "tool", worktree=True, cwd=str(tmp_path), updated_at=5.0)
        assert agents.launch_for(tab, settings).argv == ["tool"]

    def test_a_folder_gone_falls_back_to_the_project(self, tmp_path, settings):
        tab = local_tab(tmp_path, "opencode", cwd=str(tmp_path / "gone"))
        assert agents.launch_for(tab, settings).cwd == tab.project_path

    def test_any_other_command_runs_as_written(self, tmp_path, settings):
        tab = local_tab(tmp_path, '"C:/Program Files/My Tool/tool.exe" --model chat')
        launch = agents.launch_for(tab, settings)
        assert launch.argv == ["C:/Program Files/My Tool/tool.exe", "--model", "chat"]


class TestClaudeCommand:
    def test_a_claude_tab_runs_claude_bare(self, tmp_path, settings):
        tab = make_tab(tmp_path, CLAUDE)
        assert agents.claude_command(tab, settings) == [settings.claude_command]

    def test_a_local_tab_adds_offline_ai_s_profile(self, tmp_path, settings, clients):
        profile = clients / agents.CLAUDE_PROFILE
        argv = agents.claude_command(local_tab(tmp_path), settings)
        assert argv == [settings.claude_command, "--settings", str(profile)]


class TestLocalLaunchByClient:
    def test_no_client_named_is_claude_code_on_the_profile(self, tmp_path, settings, clients):
        launch = agents.local_launch(local_tab(tmp_path, None), settings, "go on")
        profile = str(clients / agents.CLAUDE_PROFILE)
        assert launch.argv[:3] == [settings.claude_command, "--settings", profile]
        assert "--session-id" in launch.argv

    def test_opencode_without_its_config_gets_no_env(self, tmp_path, settings, clients):
        tab = local_tab(tmp_path, "opencode")
        launch = agents.local_launch(tab, settings)
        assert launch == agents.Launch(tab.project_path, [settings.opencode_command], env={})

    def test_aider_with_its_configs_is_handed_both(self, tmp_path, settings, clients):
        config = put(clients / agents.AIDER_CONFIG)
        metadata = put(clients / agents.AIDER_METADATA)
        launch = agents.local_launch(local_tab(tmp_path, "aider"), settings)
        assert launch.argv == [
            settings.aider_command,
            "--config",
            str(config),
            "--model-metadata-file",
            str(metadata),
        ]


class TestCommandLine:
    @pytest.mark.parametrize(
        ("line", "argv"),
        [
            ("tool", ["tool"]),
            ("tool  --a b", ["tool", "--a", "b"]),
            ('"C:/a b/t.exe" "x y"', ["C:/a b/t.exe", "x y"]),
            ("C:\\tools\\t.exe --dir C:\\x", ["C:\\tools\\t.exe", "--dir", "C:\\x"]),
            ('tool "unclosed', ["tool", '"unclosed']),
            ("", []),
        ],
    )
    def test_split_as_a_windows_prompt_would(self, line, argv):
        assert agents.command_line(line) == argv


class TestShell:
    @pytest.mark.parametrize(
        ("argument", "quoted"),
        [("plain", "'plain'"), ("it's", "'it''s'"), ("a b", "'a b'"), ("$(x)", "'$(x)'")],
    )
    def test_powershell_quote(self, argument, quoted):
        assert agents.powershell_quote(argument) == quoted

    def test_shell_stays_open_after_the_agent(self):
        argv = agents.shell_argv("pwsh", ["claude"])
        assert argv[0] == "pwsh"
        assert "-NoExit" in argv

    def test_the_encoded_command_runs_the_agent_and_reports_its_return(self):
        argv = agents.shell_argv("pwsh", ["claude", "--resume", "x'y"])
        line = base64.b64decode(argv[-1]).decode("utf-16-le")
        assert line.startswith("& 'claude' '--resume' 'x''y';")
        assert f"`e]{SHELL_RETURNED}`e\\" in line

    def test_agent_env_drops_what_the_parent_set(self):
        env = agents.agent_env({"PATH": "p", "CLAUDECODE": "1", "WT_SESSION": "s"})
        assert env["PATH"] == "p"
        assert "CLAUDECODE" not in env
        assert "WT_SESSION" not in env
        assert env["TERM"] == "xterm-256color"

    @pytest.mark.parametrize(
        "name",
        [
            # Launched under one of these, Claude writes no transcript, so no tab resumes.
            "CLAUDE_CODE_CHILD_SESSION",
            "CLAUDE_CODE_SESSION_ID",
            "CLAUDE_CODE_SESSION_ATTENDED",
            "CLAUDE_CODE_SESSION_KIND",
            "CLAUDE_CODE_BRIDGE_SESSION_ID",
            "CLAUDE_CODE_MESSAGING_SOCKET",
            "CLAUDE_CODE_MESSAGING_TOKEN",
            "CLAUDE_CODE_ENTRYPOINT",
            "CLAUDE_PID",
        ],
    )
    def test_agent_env_drops_a_parent_claude_sessions_identity(self, name):
        assert name not in agents.agent_env({name: "x"})

    def test_agent_env_keeps_the_users_own_claude_settings(self):
        name = "CLAUDE_CODE_USE_POWERSHELL_TOOL"
        assert agents.agent_env({name: "1"})[name] == "1"
