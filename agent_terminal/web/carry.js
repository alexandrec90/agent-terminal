// The tabs open on the user's other PCs, under this one's groups: click one to carry on with
// it here. Titles come from another PC, so they only ever go in as text.

import { icon } from "./icons.js";
import { needleOf, span, timeAgo } from "./sidebar.js";

// What a row says under its title.
export function carryMeta(session, now) {
  const parts = [session.project, session.machine];
  if (session.opening) parts.push("opening…");
  else if (session.working) parts.push("working there now");
  else parts.push(timeAgo(session.updated_at, now));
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

// The sessions the filter box leaves: by title, project or PC.
export function filterCarried(sessions, query) {
  const needle = needleOf(query);
  const has = (text) => text.toLowerCase().includes(needle);
  return sessions.filter((one) => has(one.title) || has(one.project) || has(one.machine));
}

export class OtherPcs {
  // `open(session)` asks for one to be opened here.
  constructor(container, { open }) {
    this.container = container;
    this.open = open;
    this.message = null;
    this.filter = "";
    this.folded = false;
  }

  set(message) {
    this.message = message;
    this.render();
  }

  setFilter(query) {
    this.filter = query;
    this.render();
  }

  render() {
    const { message } = this;
    const sessions = filterCarried(message?.sessions ?? [], this.filter);
    const notes = [message?.error, message?.problem && `Not in step: ${message.problem}`];
    const shown = notes.filter(Boolean);
    this.container.hidden = !message?.on || (!sessions.length && !shown.length);
    if (this.container.hidden) return;
    const children = [this.head(sessions.length)];
    for (const text of shown) children.push(span("carry-note", text));
    if (!this.folded) children.push(...sessions.map((session) => this.row(session)));
    this.container.replaceChildren(...children);
  }

  head(count) {
    const head = document.createElement("div");
    head.className = "group-head";
    head.setAttribute("role", "button");
    head.setAttribute("aria-expanded", String(!this.folded));
    const fold = span("group-fold", "");
    fold.append(icon("chevron"));
    head.append(fold, span("group-name", "Other PCs"), span("group-count", String(count)));
    head.addEventListener("click", () => {
      this.folded = !this.folded;
      this.render();
    });
    this.container.classList.toggle("folded", this.folded);
    return head;
  }

  row(session) {
    const row = document.createElement("div");
    const usable = session.here && !session.opening;
    row.className = usable ? "tab carried" : "tab carried unusable";
    row.dataset.session = session.session_id;
    row.title = carryHint(session);
    const main = span("tab-main", "");
    const meta = carryMeta(session, Date.now() / 1000);
    main.append(span("tab-title", session.title), span("tab-meta", meta));
    const mark = span("tab-dot", "");
    mark.append(icon("terminal"));
    row.append(mark, main);
    if (usable) row.addEventListener("click", () => this.open(session));
    return row;
  }
}
