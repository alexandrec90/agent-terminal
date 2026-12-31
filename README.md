# Agent Terminal

A Windows terminal for Claude Code and Codex sessions: tabs grouped by project down a
sidebar instead of along a line, a tab that tells you when its agent needs you, and the
PRs those sessions become, reviewed and merged from the same window.

Each tab runs PowerShell 7 in a real pseudo-console with the agent inside it, so leaving
the agent leaves you at a shell in the same place.

## Run it

```bash
uv sync --all-extras --python 3.14      # with the app closed: it runs from this .venv
.venv\Scripts\agent-terminal.exe        # no console window
```

Starting it a second time brings the running window forward.

## Using it

| To | Do |
| --- | --- |
| Start a session | **+** on a group, or **+ New group** for any folder: a project, a pasted path, or **Browse…** |
| See who needs you | An amber tab, which blinks unless it's the one you're on |
| See what has finished | A blue tab. It holds still, and can wait as long as you like |
| Leave a tab for later | Right-click it. It greys out; right-click again to undo |
| Close a session | **×** on the tab |
| Fold a group | Click its heading; folded, it shows a count, amber or blue if a session wants you |
| Resize the sidebar | Drag its edge; double-click the edge to reset. The width is kept between launches |
| Close a group | **×** on its heading (on hover): closes every session in it after asking, and hides its PRs until a session opens there |
| Clone a repository | **+ New group** → **Clone one of your GitHub repositories…**: lists yours not yet in the projects root |
| Create a project | **+ New group** → **Create a new project from devkit…**: a name, a preset and whether to make its public GitHub repo. **Preview** shows the plan and writes nothing; **Create** runs devkit's `new-project.py` and chooses the new project. The run is kept in `new-project.log` in the data folder |
| Delete a project | The bin beside it in **+ New group**. It goes to the Recycle Bin, after a warning naming anything not pushed; one with a tab open is refused |
| Put a new line in a prompt | Shift+Enter or Ctrl+Enter |
| Copy / paste in a terminal | Right-click: copies a selection, pastes if there is none |
| Review a PR | Click its chip on a tab, or its row in a group |
| Merge or close a PR | **Merge** or **Close PR** in the review; both ask first |
| Reopen a PR's session | **Open prompt** in the review, when its worktree still holds one |
| See your day | The tally at the top: today's prompts and PRs, your average and your record. Click it for a graph by day |

Amber means the agent cannot go on without you: it asked for permission, asked a
question, failed, or is on a trust screen. Blue means it finished a turn. A grey tab
stays grey until the agent stops on you *again*.

Closing the window ends the agents and keeps the tabs: the next launch resumes every
session, with its worktree, grey state and selected tab. **×** forgets a tab for good. It
does not remove a worktree the session created, since that may hold work.

**Leaving while agents work.** Close the window: it asks, then pauses every Claude agent
that is mid-turn. The next launch resumes each one with a message telling it to check what
was cut off and carry on, with nothing for you to type. A crash or a power cut is picked up
the same way. What was running inside the turn (a command, a subagent) is stopped, not
frozen, so the agent may run it again. One that was asking you something asks again. Other
agents' tabs come back idle.

### Sleeping tabs

A Claude tab left idle and out of view for 15 minutes goes to sleep: its agent is ended,
which frees about half a gigabyte, and the tab shows a moon. Click it and the session
resumes, in a few seconds. A sleeping tab stays asleep when the app starts again.

A tab is left awake if it is working or waiting on you, holds text you have not sent, has
a background command or subagent, or ever set itself a wake-up or a schedule. So is one
whose session changed with `/clear` or `/resume`, as the tab would wake into the old one,
and every Codex tab, and a local one on OpenCode, Aider or another command. `AGENT_TERMINAL_SLEEP_AFTER_SECONDS` changes the time; `0` turns
it off.

### Local tabs: your own models

**Local** in the new-session dialog (a group's **+** included) starts a tab that codes
against your own models through the offline-ai project's
failover router, which every client PC runs. Its meta line reads `local` in its own
color, with `via <backend>` once the router has said which backend answered. Which model,
PC or cloud provider that is stays offline-ai's business: this app names none, and sends
only the endpoint's name.

**Local is greyed out while no model is running**, and its tooltip says why. The dialog
asks the router as it opens and every 5 seconds while it stays open, so a model started
meanwhile brings the choice back. A model on another PC counts: Local stays on offer while
the router can reach any in its chain.

**Turning the model on and off, from any PC.** When the router's chain has a model that
offline-ai leaves off until someone starts it (`autostart = false`), a line in the sidebar
and in the dialog names the PC it runs on and says whether it is off, loading or on, with a
**Turn on** or **Turn off** button. The button runs offline-ai's own
`python scripts/serve.py start|stop --role <role>`, which works directly on the model's own
PC and over SSH from another. Neither asks for an administrator. Loading takes a few
minutes, and Local comes back once the router reaches the model.

- **That PC cannot be reached** is its own state, with no button: neither the model's port
  nor SSH answers there. An off model on a PC that is on reads **off**.
- **A start or stop that fails** shows offline-ai's reason beside the button.
- **No line** means the router is not running, its chain has no such model, or offline-ai's
  checkout is not on this PC (`AGENT_TERMINAL_OFFLINE_AI_DIR`, by default `offline-ai`
  beside the other projects). A model offline-ai starts by itself at boot gets no button.

| `AGENT_TERMINAL_LOCAL_CLIENT` | Runs | Worktree | Resumes | Sleeps | Status |
| --- | --- | --- | --- | --- | --- |
| `claude` (the default) | `claude --settings <clients>\claude-code\settings.json` | Claude Code cuts it (`-w`) | yes, by session id | yes | OSC 7501, as any Claude Code |
| `opencode` | `opencode`, with `OPENCODE_CONFIG` at `<clients>\opencode\opencode.json` | this app cuts it | in its own worktree (`--session`) | no | from its output going quiet |
| `aider` | `aider --config <clients>\aider\.aider.conf.yml` | this app cuts it | in its own worktree (`--restore-chat-history`) | no | from its output going quiet |
| any other command line | that, as written | this app cuts it | no | no | from its output going quiet |

`<clients>` is `C:\offline-ai\clients` (`OFFLINE_AI_HOME\clients` when that is set, or
`AGENT_TERMINAL_LOCAL_CLIENTS_DIR`); a config missing there leaves the tool to read its
own. A tab keeps the tool it opened with if the setting changes.

**Worktrees** keep a less reliable model's mistakes off your main checkout. OpenCode and
Aider have no `--worktree` of their own, so for them the app runs `git worktree add`
itself, laid out as `claude -w` lays out its own: `.claude/worktrees/local-<id>` on branch
`worktree-local-<id>`, from origin's default branch (HEAD for a repository with no
origin). It stays locked, as Claude's do, until **×** forgets the tab, so nothing cleans it
up while the tab is open. A tree removed since is cut afresh at the next start. Making a worktree needs no
model, but the tab waits for its models before doing anything, so none is cut while they
are down.

**Resuming.** Neither OpenCode nor Aider says which session a tab began, so a tab takes up
the last one held in its folder. In a worktree of its own that is the tab's own
conversation, so the tab takes it up again once you have sent it anything; in a shared
folder it could be another tab's, so it starts afresh there. OpenCode's own `--continue`
means the repository's newest session rather than the folder's, so the app reads
OpenCode's record (`~/.local/share/opencode/opencode.db`, `XDG_DATA_HOME` first) and names
the session. Both were seen working on OpenCode 1.19.6 and Aider 0.86.2.

**A session stays with what it began on.** Each session id a local tab starts is written
to `local-sessions.json` in the data directory, and every way of reopening a Claude Code
session reads it first: **Resume a session** in the dialog, a PR's `prompt on disk`, and
the saved tabs. A local session reopens as Local, on your models; a Claude one as
Claude, on Anthropic's. Only sessions this app started are known: `claude --settings
<profile>` run in another terminal reopens here as a plain Claude session.

**Before a local tab starts**, the app asks the router (`/router/status`, then a request
through the `chat` endpoint, which the router tries on every backend in turn). If the
router is not running, or no backend answers, the tab says which and what the router
tried, then asks again every 15 seconds and starts the tool once one answers; its status
reads `models down, retrying`. Only that tab waits: the rest of the window works meanwhile,
the model's **Turn on** included. The router's own `up` flags are not trusted on their own:
it reports a backend `up` once its 15-second hold-off has passed, server off or not. Nor
is an answer from its `placeholder` backend, a canned reply for when no model runs: that
counts as down.

**Status without OSC 7501** (`agent_terminal/quiet.py`): output after you press Enter is
`working`, and output quiet for 5 seconds after that (`AGENT_TERMINAL_LOCAL_QUIET_SECONDS`)
is a finished turn. It cannot tell a question from an answer: Aider's `(Y)es/(N)o` and an
OpenCode permission prompt show as finished (still flagged), not as needing input. A
model slow to start answering, with no spinner drawn meanwhile, reads as finished early.

Plain Claude tabs are untouched and still talk to Anthropic.

### Updating without stopping the agents

Each tab's process lives in a **session host**, a small background process the app starts
(`agent_terminal/host.py`), not in the window. A pseudo-console ends with the process
that made it, so this is what lets the window go away and come back while an agent is
mid-turn. The host keeps each tab's recent output (about two million characters), and
the window that comes back rebuilds each tab's screen from it.

| The bar above the groups says | Do |
| --- | --- |
| `Update available: 3 commits.` | **Update**: `git pull --ff-only` and `uv sync`, then the window restarts. Agents carry on |
| the update is blocked, and why | Nothing to click: the checkout is on another branch, has local commits, or is dirty |
| `Updated: abc123 → def456` | The last update worked |
| `Update failed at …` | It names the step; the full output is in `update.log` in the data directory |
| `Older sessions use the previous session host until they end.` | The update changed the host itself. New tabs start in a new host; the old one ends with its last process, and the line goes. **Restart sessions** (two clicks) ends every agent now and resumes each one |
| `This copy of the app cannot update itself…` | It was installed as a copy (`uv tool install`, `pip install`), which has no checkout to pull. Run the `.venv\Scripts\agent-terminal.exe` it names instead |

The app checks `origin/main` at start and every half hour, from the checkout it runs
from, and counts the commits since the one it *started* on. That checkout is often
already up to date, since `land.py` fast-forwards it on every merge, but the window runs
the code it started with until it restarts. Closing the window still ends everything, host included. If the window crashes,
the host keeps the agents for an hour (`AGENT_TERMINAL_HOST_ORPHAN_SECONDS`) for the next
launch to take back. If the host cannot start, the app runs the agents itself as it did
before, and a restart ends them.

### Carrying on at another PC

A Claude tab open on one of your PCs can be opened on another, with its conversation, its
worktree, its commits and its uncommitted changes. The PC it came from can be off: each
PC leaves its sessions on one that stays on, and reads the others' from there.

To set it up, name that PC in `sync-host.txt` in each PC's data directory
(`%LOCALAPPDATA%\AgentTerminal`), as `ssh <name>` reaches it without a password, or set
`AGENT_TERMINAL_SYNC_HOST`. It needs an SSH server and nothing of this app: the sessions
are plain files in `.agent-terminal-sync` in its home. They hold whole conversations, so
make it a PC only you use. A folder's path works too. The projects must be cloned at the
same paths on every PC.

| The sidebar shows | Do |
| --- | --- |
| a muted tab with *on …*, in its project's group | It is open on that PC, asleep there or not. Click it to open it here. Once closed here it is gone from here, until that PC goes on with it; the group's **+** still has it. Its **x** closes it on that PC too, without opening it here: within a minute or so, or when the app next runs there. A tab that has gone on since stays open and is listed again |
| a tab with *continued on …* | Click the chip, or just wake the tab: it picks up what the other PC did |
| a tab with *also changed on …* | You went on with it in both places. Click the chip to open the other side as a second tab, in a worktree and branch of its own. Nothing is overwritten |

A session is saved a few seconds after each turn ends, and once more as the app closes if
its agent was mid-turn. That one is marked *paused mid-turn* on your other PCs: open it on
any of them and its agent carries on there. Its first PC then leaves it alone while the
other works, and picks up what was done. Closing takes up to 20 seconds more to send paused
sessions, after the window has gone, so give a laptop that long before you shut its lid.
One that was not sent in time, or whose PC crashed or lost power, arrives as of its last
finished turn, and carries on by itself only on its own PC.

A group's **+** lists the sessions your other PCs closed along with this one's, marked
*on …*. While the app runs, each PC saves its Claude sessions of the last 30 days, one
every few seconds, and keeps them for the others for 60. One over 50 MB, or whose worktree
is gone, is left out unless a tab had it open.

What does not travel: files git ignores (`.env`, build output), the uncommitted files of a
tab in a project's own checkout rather than a worktree, which changes were staged, and
Codex, PowerShell and other tools' tabs.

### Starting somewhere new

The dialog says what will happen before you press Start. In a folder an agent has not
seen, it asks you to trust it on its own screen: choosing **Yes** in a Claude worktree tab
carries on into the worktree without another click, because `claude -w` itself refuses
instead of asking. Nothing here grants trust for you.

A worktree needs a repository with a commit. In a folder without one the dialog offers
**Initialize git and commit this folder**, which stages everything there, so look at what
is in it first. Nothing is pushed.

### PRs

Every repository under the projects root, and every one a tab is in, is asked about its
open PRs each minute. So a project with an open PR has a group even with no session in it.

| A tab shows | Meaning |
| --- | --- |
| nothing | A prompt with nothing shipped yet |
| `ship queued` | `logs/ship-intent.md` is waiting for the fix pass |
| `ship refused` | The pass tried that intent and could not ship it |
| `PR #12 ✓` | Its PR is open; `✗` checks failing, `…` running, `conflicts` needs a rebase |
| `PR #12 merged` / `closed` | Its PR is done, and the tab is yours to close |
| **Create PR** | It has changes and no PR: click to have its agent run devkit's `land` skill |
| **Push** | Its PR is open and it has changes the PR has not: the same skill adds them |
| **New PR** | Its PR merged and it has changes since: its agent ships those alone as a new one |

No button shows while `gh` cannot say whether the branch has a PR: a squash-merged
branch's commits would otherwise read as never shipped.

The button needs the project to have the `land` skill, and works while the agent is at its
prompt. It types there, so anything already typed is sent along with it.

Beside a PR, an icon for each thing that judges it, gray until it has and then green or red:
CI (GitHub's checks), local tests and E2E (devkit's scheduled tiers, which run after the
merge, so a red may be another change's doing), and live. Live is green once the main
checkout has the merge, or for this app once it has restarted on it. A type the project
does not have shows no icon.

A PR no tab holds is a row of its own in its group, marked `prompt on disk` if the
worktree it came from still has a session to reopen. A tab and a PR are matched by the
branch checked out in the tab's folder, so this works for sessions started outside the
app, and follows a branch the fix pass renames.

Merging squashes, as the harness's own merges do. It does not delete the branch: the
repository's delete-on-merge setting covers the remote, and `worktree.py reconcile` owns
the worktree.

### The tally

Prompts are those Claude Code records in `~/.claude/history.jsonl`, typed in this app or
anywhere else. Claude's own commands, such as `/clear`, and prompts the fix pass dispatched
are not counted. A PR counts if a session you prompted opened it, or was on its branch
first (`agent_terminal/own_prs.py`); scheduled tasks, fixers and bots are left out. Codex
is in neither count. The average is over days that had any, before today; the record can
be today's.

The graph's project picker shows the same for one project, each choice naming its counts
for today, and a group's heading shows its project's prompts and PRs today, on a day it
had any. A prompt belongs to the project it was typed in: a worktree's to its
repository, a subfolder's to its folder under the projects root. A PR belongs to the
project its repository is named after.

## How a tab knows

No agent hook is involved. Both CLIs report their state to the terminal with an OSC 7501
sequence, and Claude only does so once the terminal answers its `7501;?` query.
`agent_terminal/attention.py` reads a copy of the output for those and answers the query;
the sequences themselves were captured from real sessions, not taken from a spec.

Claude takes a session id on its command line, so its tabs can always resume. Codex
chooses its own and writes it to `~/.codex/sessions/`, so a Codex tab finds its session
there by start time and directory (`agent_terminal/codex_sessions.py`). Two Codex sessions
started in one project at the same moment, one of them outside this app, could be
matched to the wrong tab.

## Develop

```bash
python scripts/run-tests.py     # the tests for what changed
python scripts/e2e.py --ci      # the real window, driven over DevTools (needs Windows)
```

`tests/e2e/` runs the real app with `tests/e2e/fake_agent.py` in place of an agent CLI and
`tests/e2e/fake_gh.py` in place of `gh`, so no test can touch a real PR. The suite proper
fakes the pseudo-console, because CI is Linux.

xterm.js and its addons are committed in `agent_terminal/web/vendor/`, so neither running
nor updating the app needs npm. Dependabot moves their versions in `web-libraries/`, and
`python scripts/vendor_web.py` (this one needs npm) copies the locked versions in. The
gate stays red on a bump until that has run on its branch.

## Layout

```text
agent_terminal/              the app
  attention.py               what a tab's output says about its agent
  agents.py                  how each agent is launched and resumed
  codex_sessions.py          finding a Codex tab's session on disk
  local_models.py            whether offline-ai's router can answer a local tab
  model_power.py             turning the local model on and off, on whichever PC it runs
  quiet.py                   a local tool's state, from its output, when it reports none
  local_sessions.py          which Claude Code sessions began local, so they reopen local
  runner.py                  a tab's process; pty_session.py is the pseudo-console
  sleeper.py                 putting idle tabs to sleep and waking them
  rest.py                    whether a session can be ended now and resumed later
  pausing.py                 carrying on with a turn the app's close cut off
  processes.py               what is running under an agent
  sessions.py                where a tab's process lives: here, or in the session host
  host.py                    the session host, which outlives the window
  host_client.py             the app's side of it; host_protocol.py is the wire format
  updates.py                 checking for an update, and the restart the page asks for
  relaunch.py                the helper that updates the checkout and starts the app again
  detached.py                starting a process that outlives the app
  manager.py                 the tabs, and every change the page can ask for
  carry_sync.py              the sessions of your other PCs, and taking one up here
  carry_shelf.py             where each session stands on each PC; carry_rounds.py saves them
  carry_past.py              the closed sessions each PC saves for, and offers from, the others
  carry_closing.py           closing a tab that is open on another PC
  carry.py                   saving one session and putting it back on another PC
  carry_work.py              its worktree as a git commit; carry_transcript.py its words
  carry_store.py             the PC that keeps them, over SFTP
  desktop.py                 what the page asks of the machine outside its tabs
  folders.py                 scoping a tab to any folder
  gitinfo.py                 what a folder is to git, mostly read straight from .git
  trust.py                   reading whether an agent trusts a folder
  prs.py                     pull requests through `gh`
  pr_board.py                keeping PRs current and tying them to tabs
  prompts.py                 finding the session that worked in a worktree
  productivity.py            each day's prompts and PRs, for the tally
  own_prs.py                 which PRs came from a session you prompted
  shipping.py                where a worktree stands with the fix pass
  server.py                  the loopback server the window's page talks to
  store.py                   the session file
  web/                       the page; web/vendor/ is xterm.js
web-libraries/               the versions of what web/vendor/ holds
tests/                       tests; tests/e2e/ is the window, in the ci_e2e tier
scripts/                     project scripts (Python, each with tests)
scripts/hooks/               vendored agent harness — edit upstream in devkit
.devkit.toml                 the per-project harness seam (NOT vendored)
```

## CI

`.github/workflows/pr-gate.yml` runs lint, tests, and the harness drift check on
every PR. The drift check is only meaningful when it can see devkit — if it prints
"nothing to do (skipping)", the gate is inert and the wiring needs fixing. Locally,
where `DEVKIT_DIR` is usually unset, `pre-commit run devkit-drift --all-files` is the
same check against the devkit rev pinned in `.pre-commit-config.yaml`.

Tests that need Windows itself are marked `ci_e2e`, which plain `pytest` and the Linux
jobs deselect. The gate's `E2E` job runs them with `python scripts/e2e.py --ci` on
`windows-latest`, on the default branch only; a red run reaches the fix pass. Tests only
this workstation could run would be marked `local` and run nightly by devkit's
`devkit-local-e2e` job; none is, so `.devkit.toml` sets `[delivery] e2e = "ci"`.

`.github/dependabot.yml` opens weekly dependency PRs, and
`.github/workflows/dependabot-automerge.yml` merges every one of them once the gate
passes, majors included: the gate is the review, so keep it covering what you care
about. To hold one bump back, close it or comment `@dependabot ignore this major
version`: a removed `automerge` label comes back on Dependabot's next rebase.

That auto-merge workflow is **vendored** from devkit, so `sync-devkit.py --check`
compares it byte-for-byte and editing it here shows up as drift. Keep the gate's title
`PR Gate`: the auto-merge workflow waits on it by name, and a rename makes the merge job
inert without turning anything red.

`.github/actions/setup-python-env/` is **yours**, by contrast. devkit shipped it through
that same channel for one release and pulled it back out when two projects turned out to
install in ways `uv sync` cannot express, so it now arrives from `templates/` as a
one-shot copy: nothing compares it, and rewriting its steps to match how this project
installs is the supported move rather than drift. What owning it costs is the other
direction — later devkit fixes to that file never reach here.
