// The sessions a group's "+" offers to bring back: those on disk in the project's folders
// that no tab has open, and those the user's other PCs saved. Titles are what the user typed, so they only ever go in as text.

import { icon } from "./icons.js";
import { prChipFace, shipChip, span } from "./sidebar.js";

// A local session reopens on the models it began with, never on Anthropic's.
const AGENT_NAMES = { claude: "Claude", codex: "Codex", local: "Local" };
const MINUTE = 60;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
// A list still not in after this is logged as stuck.
const STUCK_MS = 10_000;

export function ago(seconds) {
  if (seconds < MINUTE) return "just now";
  if (seconds < HOUR) return `${Math.floor(seconds / MINUTE)}m ago`;
  if (seconds < DAY) return `${Math.floor(seconds / HOUR)}h ago`;
  return `${Math.floor(seconds / DAY)}d ago`;
}

export function sessionMeta(session, now) {
  const parts = [AGENT_NAMES[session.agent] ?? session.agent];
  if (session.machine) parts.push(`on ${session.machine}`);
  parts.push(session.branch ?? session.tree_name);
  parts.push(ago(Math.max(0, now - session.last_active)));
  return parts.join(" · ");
}

// Where the session's work stands, in the order it gets there: intent, PR, deployed.
export function stateChips(session) {
  const chips = [];
  if (session.ship) chips.push(shipChip(session.ship));
  const { pr } = session;
  if (!pr) return chips;
  const [name, text] = prChipFace(pr);
  const chip = span(`tab-chip pr ${pr.state.toLowerCase()} checks-${pr.checks}`, "");
  chip.append(icon(name), text);
  chip.title = pr.title;
  chips.push(chip);
  if (pr.state === "MERGED") {
    const deployed = span(`tab-chip deploy${pr.deployed ? " deployed" : ""}`, "");
    deployed.append(icon(pr.deployed ? "check" : "pending"));
    deployed.append(pr.deployed ? "deployed locally" : "not pulled locally");
    deployed.title = pr.deployed
      ? "The main checkout has this merge"
      : "The main checkout has not pulled this merge yet";
    chips.push(deployed);
  }
  return chips;
}

function untitled(session) {
  return `${AGENT_NAMES[session.agent] ?? session.agent} session`;
}

export function renderPastSession(session, now, resume) {
  const row = document.createElement("button");
  row.type = "button";
  row.className = "past-session";
  row.dataset.session = session.session_id;
  const title = session.title || untitled(session);
  // The full title first, as CSS may cut it to "...", then where the session ran.
  const where = session.machine ? `${session.tree} on ${session.machine}` : session.tree;
  row.title = `${title}\n${where}`;
  const main = span("tab-main", "");
  main.append(span("tab-title", title), span("tab-meta", sessionMeta(session, now)));
  const chips = stateChips(session);
  if (chips.length) {
    const holder = span("past-chips", "");
    holder.append(...chips);
    main.append(holder);
  }
  row.append(main);
  row.addEventListener("click", () => resume(session));
  return row;
}

// The list's box keeps one height whatever it holds (see #resume-list), so nothing below it
// moves under the pointer when the sessions arrive.
export function renderPastSessions(container, sessions, now, resume, agent = null) {
  container.setAttribute("aria-busy", String(sessions === null));
  if (sessions === null) {
    const note = span("past-note past-loading", "");
    note.append(icon("working"), "Looking for sessions…");
    container.replaceChildren(note);
    return;
  }
  // Only the chosen provider's: a session resumes on what it began with, never another.
  const shown = agent ? sessions.filter((s) => s.agent === agent) : sessions;
  if (shown.length === 0) {
    const which = agent ? `${AGENT_NAMES[agent] ?? agent} ` : "";
    container.replaceChildren(span("past-note", `No other ${which}sessions here.`));
    return;
  }
  container.replaceChildren(...shown.map((s) => renderPastSession(s, now, resume)));
}

// The dialog's list of them. Only a group has a project to look in for its other sessions.
// `agent` reads the provider chosen in the dialog; the list shows that provider's alone.
export class PastSessions {
  // `view` reads the dialog around the list: `agent()`, `isOpen()` and `canStart()`.
  constructor(requests, close, view) {
    this.requests = requests;
    this.close = close;
    this.agent = view.agent;
    this.view = view;
    this.fixed = null;
    this.sessions = null;
    this.field = document.getElementById("resume-field");
    this.list = document.getElementById("resume-list");
  }

  open(fixed) {
    clearTimeout(this.timer);
    this.fixed = fixed;
    this.field.hidden = fixed === null;
    if (!fixed) return;
    this.openedAt = performance.now();
    this.render(null);
    this.requests.listPast(fixed.path);
    this.timer = setTimeout(() => {
      if (this.view.isOpen() && this.sessions === null) this.report(false);
    }, STUCK_MS);
  }

  // The backend's list; it may come twice, the second time with what GitHub said.
  set(message) {
    if (message.requested !== this.fixed?.path) return;
    const elsewhere = message.sessions.filter((session) => session.machine).length;
    if (this.sessions === null) this.report(true, elsewhere);
    this.render(message.sessions);
  }

  // What the user sees, for the app's log: once the list is in, and once when it is not
  // after `STUCK_MS`. Said over a lost connection, it is sent when that is back.
  report(listed, otherPcs = 0) {
    this.requests.pastShown({
      listed,
      other_pcs: otherPcs,
      waited_ms: Math.round(performance.now() - this.openedAt),
      can_start: this.view.canStart(),
    });
  }

  // Another provider chosen: the same list, filtered afresh.
  refilter() {
    if (this.fixed) this.render(this.sessions);
  }

  render(sessions) {
    this.sessions = sessions;
    const resume = (session) => {
      // Another PC's is not on this disk to resume: it is brought here first.
      if (session.machine) this.requests.openCarried(session);
      else this.requests.resume({ path: this.fixed.path, session_id: session.session_id });
      this.close();
    };
    renderPastSessions(this.list, sessions, Date.now() / 1000, resume, this.agent());
  }
}
