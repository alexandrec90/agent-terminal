"""A tab's state for a local tool that reports none: OpenCode and Aider send no OSC 7501.

It is read from the output alone, as the states `attention.advance` takes:

    idle      the tool has drawn its screen and gone quiet, before anything was sent
    working   output after the user pressed Enter: the tool has taken the turn
    done      output quiet for `quiet_seconds` since: the turn is taken to be over

What it cannot tell:

- A question from a finished turn. Aider's "Add file to the chat? (Y)es/(N)o" and an
  OpenCode permission prompt go quiet like an answer does, so they show as finished
  (which still flags the tab) rather than as needing input.
- A turn that goes quiet while still running: a model slow to start answering (a long
  prompt on a CPU backend), with no spinner drawn meanwhile, reads as finished early.
- Work the user did not start with Enter, such as a tool that carries on by itself.
- The tool leaving: that is the shell's own `clear` (`agents.shell_argv`), after which
  this stops reading, since a shell's output means nothing here.
"""

from __future__ import annotations

from agent_terminal.attention import CTRL_C, IDLE, WORKING, is_user_input

DONE = "done"


class QuietWatch:
    """Turns input and output times into states. Pure: the runner keeps the clock."""

    def __init__(self, quiet_seconds: float) -> None:
        self.quiet_seconds = quiet_seconds
        self._submitted = False
        self._busy = False
        self._settled = False
        self._last_output: float | None = None

    def on_input(self, data: str) -> None:
        """Enter sends a turn; Ctrl+C abandons what was typed."""
        if not is_user_input(data):
            return
        if data.endswith("\r"):
            self._submitted = True
        elif data.endswith(CTRL_C):
            self._submitted = False

    def on_output(self, now: float) -> str | None:
        """A state to report on this output, if it is news."""
        self._last_output = now
        if self._submitted:
            self._submitted = False
            if not self._busy:
                self._busy = True
                return WORKING
        return None

    def due_in(self, now: float) -> float:
        """Seconds until output will have been quiet long enough, 0 once it has or before
        any. A timer may fire early: asyncio runs one up to a clock tick before its time,
        and Windows' monotonic clock ticks every 15.6 ms."""
        if self._last_output is None:
            return 0.0
        return max(0.0, self._last_output + self.quiet_seconds - now)

    def check(self, now: float) -> str | None:
        """A state to report once output has been quiet long enough, if it is news."""
        if self._last_output is None or now - self._last_output < self.quiet_seconds:
            return None
        if self._busy:
            self._busy = False
            self._settled = True
            return DONE
        if not self._settled:
            self._settled = True
            return IDLE
        return None
