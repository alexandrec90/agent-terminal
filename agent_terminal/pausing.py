"""Turns cut off by the app closing, and carrying on with them when their tab next starts.

A process cannot be frozen and thawed later, let alone on another PC. But Claude writes
its conversation down as it goes, so a turn is paused by ending the agent, and carried on
with by resuming the session with a message that says so. `Tab.mid_turn` is kept up to
date as the agent reports, so a crash or a power cut pauses a turn as a close does.

Claude Code tabs only: no other tool takes a message as it resumes (`agents.launch_for`).
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import TYPE_CHECKING

from agent_terminal import agents, attention
from agent_terminal.close_guard import BUSY_STATUSES
from agent_terminal.store import Tab

if TYPE_CHECKING:
    from agent_terminal.runner import LiveTab

log = logging.getLogger(__name__)

# It must never read as a yes: the turn may have stopped on a permission prompt.
CARRY_ON_PROMPT = (
    "The app running this session was closed in the middle of your turn, and the session"
    " has just been resumed, possibly on another PC. Commands and subagents that were"
    " running then have been stopped. Check what state they left things in, then carry on"
    " with what you were doing. This message is automatic: it answers no question and"
    " grants no permission you were waiting for, so ask again if you still need to."
)
# All read by `checks/paused_turns.py`.
PAUSED_LINE = "session %s of tab %s paused mid-turn"
CARRIES_ON_LINE = "session %s is told to carry on with its paused turn"
AT_WORK_LINE = "session %s is at work again on its paused turn"
LEFT_LINE = "session %s is not carried on as paused here: it went on at another PC"


def note_state(live: LiveTab) -> None:
    """Keep the tab's `mid_turn` true to what its agent last reported."""
    tab = live.tab
    if live.carrying_on:
        if live.status in (attention.STARTING, attention.IDLE):
            return  # Claude sets a title, and reports itself up, before it takes the message
        live.carrying_on = False
        if live.status == attention.WORKING:
            log.info(AT_WORK_LINE, tab.session_id)
    busy = live.status in BUSY_STATUSES and not live.awaiting_trust
    tab.mid_turn = busy and agents.speaks_claude(tab)


def prompt_for(tab: Tab) -> str | None:
    """What to resume the tab's session with: nothing, unless its turn was cut off."""
    return CARRY_ON_PROMPT if tab.mid_turn and agents.speaks_claude(tab) else None


def note_start(live: LiveTab) -> None:
    """The tab's session is being resumed with `prompt_for`'s message, if it gave one."""
    if prompt_for(live.tab) is not None:
        live.carrying_on = True
        log.info(CARRIES_ON_LINE, live.tab.session_id)


def leave_to_other_pc(tab: Tab) -> None:
    """Another PC has gone on with the session: two agents must not do the same work."""
    if tab.mid_turn:
        tab.mid_turn = False
        log.info(LEFT_LINE, tab.session_id)


def log_paused(tabs: Iterable[Tab]) -> None:
    """Name the turns the app's close is cutting off."""
    for tab in tabs:
        if tab.mid_turn:
            log.info(PAUSED_LINE, tab.session_id, tab.id)
