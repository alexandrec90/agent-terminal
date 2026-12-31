// The sessions of the user's other PCs: a row for each tab open there, in its project's
// group, and what there is to say of them all under the groups. Titles come from another
// PC, so they only ever go in as text.

import { icon } from "./icons.js";
import { closeButton, marked, needleOf, span, timeLabel } from "./sidebar.js";

// What a row says under its title. Its project is its group's name.
export function carryMeta(session) {
  const parts = [`on ${session.machine}`];
  if (session.opening) parts.push("opening…");
  else if (session.working) parts.push("working there now");
  else if (session.paused) parts.push("paused mid-turn");
  return parts.join(" · ");
}

export function carryHint(session) {
  const lines = [session.title];
  if (!session.here) {
    lines.push(`${session.project} is not on this PC: clone it first, from + New group`);
    return lines.join("\n");
  }
  if (session.working) {
    lines.push(`Its agent is mid-turn on ${session.machine}: this opens it as of its last turn`);
  } else if (session.paused) {
    lines.push(`Paused as ${session.machine} closed: click, and its agent carries on here`);
  } else {
    lines.push(`Click to carry on here with what ${session.machine} saved`);
  }
  if (session.left_behind) {
    lines.push(
      `${session.left_behind} uncommitted files stay on ${session.machine}: ` +
        "it works in the main checkout, not a worktree",
    );
  }
  return lines.join("\n");
}

// What the row's "x" does. The app there closes the tab only if its agent is resting.
function closeCarried(session, close) {
  const { machine } = session;
  if (session.working) {
    const label = `Its agent is mid-turn on ${machine}: it can be closed once that turn ends`;
    return closeButton(label, () => {}, true);
  }
  const label = `Close tab, on ${machine} too: at once, or when Agent Terminal next runs there`;
  return closeButton(label, () => close(session), session.opening);
}

// A tab open on another PC. `open(session)` asks for it to be opened here, and
// `close(session)` for it to be closed there.
export function carriedRow(session, filter, { open, close }) {
  const row = document.createElement("div");
  const usable = session.here && !session.opening;
  row.className = usable ? "tab carried" : "tab carried unusable";
  row.dataset.session = session.session_id;
  row.title = carryHint(session);
  const main = span("tab-main", "");
  const line = span("tab-line", "");
  line.append(marked("tab-title", session.title, needleOf(filter)), timeLabel(session));
  main.append(line, span("tab-meta", carryMeta(session)));
  const mark = span("tab-dot", "");
  mark.append(icon("terminal"));
  row.append(mark, main, closeCarried(session, close));
  if (usable) row.addEventListener("click", () => open(session));
  return row;
}

// Why the other PCs' sessions are not in step, one that could not be opened, and any on
// its way here with no row to say so.
export function renderCarryNotes(container, message) {
  const notes = [
    ...(message.opening ?? []).map((text) => ["carry-note opening", text]),
    ["carry-note", message.error],
    ["carry-note", message.problem && `Other PCs not in step: ${message.problem}`],
  ].filter(([, text]) => text);
  container.hidden = !message.on || !notes.length;
  container.replaceChildren(...notes.map(([name, text]) => span(name, text)));
}
