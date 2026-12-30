// The tab groups: one per folder with a session or an open PR, or kept from one until
// its own close removes it, in the order the user
// dragged them into, then the order they first appeared. PR text was written by whoever
// opened it, so it only ever goes in as text.

import { gateIcons, landButton } from "./delivery.js";
import { icon } from "./icons.js";

const STATUS_TEXT = {
  starting: "starting",
  working: "working",
  blocked: "needs your input",
  idle: "ready",
  shell: "PowerShell",
  exited: "exited",
  asleep: "asleep",
  "no-models": "models down, retrying",
};

// A local tab's tool, as its meta line names it; Claude Code with the profile is plain "local".
export function localKind(tab) {
  const client = tab.local_client;
  if (!client || client === "claude") return "local";
  const known = { opencode: "OpenCode", aider: "Aider" };
  return `local ${known[client] ?? client.split(/\s+/)[0]}`;
}

const ATTENTION_TEXT = { input: "needs your input", finished: "finished" };

// Each names a symbol in icons/ui.svg.
const CHECK_ICON = { passing: "check", failing: "failing", pending: "pending", none: "pr-open" };

function group(groups, path, name) {
  if (!groups.has(path)) {
    groups.set(path, { path, name, tabs: [], carried: [], prs: [] });
  }
  return groups.get(path);
}

// `kept` is the groups that stay with no tab in them, `{path, name}` each: only a
// group's own close removes one. `carried` is the sessions open on the user's other PCs.
export function groupItems(tabs, prs, order = [], kept = [], carried = []) {
  const groups = new Map();
  for (const tab of tabs) {
    group(groups, tab.project_path, tab.project).tabs.push(tab);
  }
  for (const pr of prs) {
    group(groups, pr.repo, pr.project).prs.push(pr);
  }
  for (const entry of kept) {
    group(groups, entry.path, entry.name);
  }
  // Last, so a project only another PC has open comes after this one's.
  for (const session of carried) {
    group(groups, session.project_path, session.project).carried.push(session);
  }
  const rank = (entry) => {
    const index = order.indexOf(entry.path);
    return index < 0 ? Infinity : index;
  };
  // Stable: the groups the order does not name keep the order they appeared in.
  return [...groups.values()].sort((a, b) => {
    const [ra, rb] = [rank(a), rank(b)];
    return ra === rb ? 0 : ra < rb ? -1 : 1;
  });
}

const MINUTE = 60;
const UNITS = [
  ["year", 365 * 24 * 3600],
  ["month", 30 * 24 * 3600],
  ["week", 7 * 24 * 3600],
  ["day", 24 * 3600],
  ["hour", 3600],
  ["minute", MINUTE],
];

// "just now", "5 minutes ago", "1 day ago": the largest whole unit, rounded down. Both
// times are in seconds.
export function timeAgo(then, now) {
  const elapsed = Math.max(0, now - then);
  for (const [unit, seconds] of UNITS) {
    const count = Math.floor(elapsed / seconds);
    if (count >= 1) return `${count} ${unit}${count === 1 ? "" : "s"} ago`;
  }
  return "just now";
}

function lastUpdated(tab) {
  return tab.updated_at ?? tab.created_at;
}

export function timeLabel(tab) {
  const at = lastUpdated(tab);
  const label = span("tab-time", timeAgo(at, Date.now() / 1000));
  label.dataset.at = at;
  label.title = `Last updated ${new Date(at * 1000).toLocaleString()}`;
  return label;
}

// Keeps every "… ago" true without redrawing the sidebar.
export function refreshTimes(container) {
  const now = Date.now() / 1000;
  for (const label of container.querySelectorAll(".tab-time")) {
    label.textContent = timeAgo(Number(label.dataset.at), now);
  }
}

// ---- Dragging ----
//
// A tab moves only among its own group's tabs, and a group only among the groups. Only
// where a drop is allowed does `dragover` call `preventDefault`, so anywhere else the
// pointer shows that it is not. The sidebar is redrawn on every state message, which
// would take the dragged row away mid-drag: `actions.dragging` holds that off.

let dragged = null;

function clearMarks(container) {
  for (const marked of container.querySelectorAll(".drop-before, .drop-after")) {
    marked.classList.remove("drop-before", "drop-after");
  }
}

function lowerHalf(element, event) {
  const box = element.getBoundingClientRect();
  return event.clientY > box.top + box.height / 2;
}

function startDrag(event, what, actions) {
  dragged = what;
  event.dataTransfer.effectAllowed = "move";
  // Some engines start no drag without data.
  event.dataTransfer.setData("text/plain", "");
  actions.dragging(true);
}

function endDrag(element, actions) {
  dragged = null;
  const container = element.closest("#groups") ?? document;
  clearMarks(container);
  for (const lifted of container.querySelectorAll(".dragging")) {
    lifted.classList.remove("dragging");
  }
  actions.dragging(false);
}

// Over `element`, a `kind` drop is allowed where `accepts` says so: mark which side of it
// the dragged item would land.
function dropTarget(element, kind, accepts, land) {
  element.addEventListener("dragover", (event) => {
    if (dragged?.kind !== kind || !accepts(dragged)) return;
    event.preventDefault();
    event.stopPropagation();
    event.dataTransfer.dropEffect = "move";
    clearMarks(element.closest("#groups") ?? document);
    element.classList.add(lowerHalf(element, event) ? "drop-after" : "drop-before");
  });
  element.addEventListener("drop", (event) => {
    if (dragged?.kind !== kind || !accepts(dragged)) return;
    event.preventDefault();
    event.stopPropagation();
    land(dragged, lowerHalf(element, event));
  });
}

function draggableTab(row, tab, groupTabs, actions) {
  row.draggable = true;
  row.addEventListener("dragstart", (event) => {
    event.stopPropagation();
    row.classList.add("dragging");
    startDrag(event, { kind: "tab", id: tab.id, path: tab.project_path }, actions);
  });
  row.addEventListener("dragend", () => endDrag(row, actions));
  dropTarget(
    row,
    "tab",
    (what) => what.path === tab.project_path && what.id !== tab.id,
    (what, after) => {
      const before = after ? nextTabId(groupTabs, tab.id) : tab.id;
      if (before !== what.id) actions.moveTab(what.id, before);
    },
  );
}

// The tab after `id` in its group, or null when it is the last: what `move_tab` takes as
// `before` for a tab dropped below `id`.
export function nextTabId(groupTabs, id) {
  const index = groupTabs.findIndex((tab) => tab.id === id);
  return groupTabs[index + 1]?.id ?? null;
}

// Where a group dropped beside `target` puts every group: the paths, in their new order.
export function reorderedPaths(paths, moved, target, after) {
  const rest = paths.filter((path) => path !== moved);
  const index = rest.indexOf(target);
  if (index < 0) return paths;
  rest.splice(after ? index + 1 : index, 0, moved);
  return rest;
}

function draggableGroup(section, head, entry, paths, actions) {
  head.draggable = true;
  head.addEventListener("dragstart", (event) => {
    section.classList.add("dragging");
    startDrag(event, { kind: "group", path: entry.path }, actions);
  });
  head.addEventListener("dragend", () => endDrag(section, actions));
  dropTarget(
    section,
    "group",
    (what) => what.path !== entry.path,
    (what, after) => actions.orderGroups(reorderedPaths(paths, what.path, entry.path, after)),
  );
}

// What a tab wants of the user. One waiting for its models wants nothing yet: what its last
// window saved is about a session that is not back, and would hide what it waits on.
function attentionOf(tab) {
  return tab.status === "no-models" ? "" : tab.attention;
}

function needsInput(tab) {
  return tab.awaiting_trust || attentionOf(tab) === "input";
}

function tabClasses(tab, activeId) {
  const classes = ["tab", tab.status];
  if (tab.agent === "local") classes.push("local");
  if (tab.limited_until) classes.push("limited");
  if (tab.id === activeId) classes.push("active");
  if (tab.parked) classes.push("parked");
  else if (needsInput(tab)) classes.push("attention", "input");
  else if (attentionOf(tab) === "finished") classes.push("attention", "finished");
  return classes.join(" ");
}

function statusWord(tab) {
  if (tab.parked) return "for later";
  if (tab.awaiting_trust) return "trust this folder to go on";
  return ATTENTION_TEXT[attentionOf(tab)] ?? STATUS_TEXT[tab.status];
}

// ---- Filtering ----
//
// The box under the meters narrows the sidebar as the user types. A group whose name
// matches shows whole; any other shows only its tabs and PRs whose titles match, and goes
// when none does. Another PC's session matches by that PC's name too. Matching ignores case
// and the box's outer spaces.

export function needleOf(query) {
  return (query ?? "").trim().toLowerCase();
}

function tabName(tab) {
  return tab.title || tab.agent;
}

export function filterGroups(entries, query) {
  const needle = needleOf(query);
  if (!needle) return entries;
  const has = (text) => text.toLowerCase().includes(needle);
  return entries.flatMap((entry) => {
    if (has(entry.name)) return [entry];
    const tabs = entry.tabs.filter((tab) => has(tabName(tab)));
    const carried = entry.carried.filter((one) => has(one.title) || has(one.machine));
    const prs = entry.prs.filter((pr) => has(pr.title));
    const matches = tabs.length || carried.length || prs.length;
    return matches ? [{ ...entry, tabs, carried, prs }] : [];
  });
}

// Every `[start, end)` where `needle` (already lowercased) occurs in `text`, ignoring
// case, left to right and never overlapping.
export function matchRanges(text, needle) {
  const ranges = [];
  if (!needle) return ranges;
  const lower = text.toLowerCase();
  let at = lower.indexOf(needle);
  while (at >= 0) {
    ranges.push([at, at + needle.length]);
    at = lower.indexOf(needle, at + needle.length);
  }
  return ranges;
}

// `span(className, text)` with each match of `needle` in a <mark>.
export function marked(className, text, needle) {
  const element = span(className, "");
  let from = 0;
  for (const [start, end] of matchRanges(text, needle)) {
    const mark = document.createElement("mark");
    mark.textContent = text.slice(start, end);
    element.append(text.slice(from, start), mark);
    from = end;
  }
  element.append(text.slice(from));
  return element;
}

// When a usage limit resets, in the user's own clock: "resets 7:30 PM", with the day
// when it is not today's. Both times are in epoch seconds.
export function resetText(until, now) {
  const at = new Date(until * 1000);
  const time = at.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
  const today = at.toDateString() === new Date(now * 1000).toDateString();
  const when = today ? time : `${at.toLocaleDateString([], { weekday: "short" })} ${time}`;
  return until > now ? `limit · resets ${when}` : `limit reset ${when}`;
}

function limitHint(tab) {
  const at = new Date(tab.limited_until * 1000).toLocaleString();
  const then = tab.resumes_after_limit ? `; it will be sent "continue" then` : "";
  return `Stopped at its usage limit until ${at}${then}`;
}

// The states with an icon of their own; the rest keep the plain dot.
function stateIcon(tab) {
  // First: the row's color still says whether it is parked, finished or waiting.
  if (tab.limited_until) return "pending";
  if (tab.status === "asleep") return "asleep";
  if (tab.parked) return "parked";
  if (needsInput(tab) || tab.status === "blocked") return "input";
  if (attentionOf(tab) === "finished") return "finished";
  if (tab.status === "exited") return "exited";
  if (tab.status === "working") return "working";
  return null;
}

function stateMark(name) {
  const mark = span("tab-dot", "");
  if (name) mark.append(icon(name));
  return mark;
}

export function tabMeta(tab) {
  const parts = [tab.agent === "local" ? localKind(tab) : tab.agent];
  if (tab.agent === "local" && tab.backend) parts.push(`via ${tab.backend}`);
  if (tab.worktree) parts.push("worktree");
  const now = Date.now() / 1000;
  const word = tab.limited_until ? resetText(tab.limited_until, now) : statusWord(tab);
  parts.push(word);
  if (tab.status === "asleep" && word !== "asleep") parts.push("asleep");
  return parts.join(" · ");
}

export function span(className, text) {
  const element = document.createElement("span");
  element.className = className;
  element.textContent = text;
  return element;
}

// A row's tooltip: its full title first, as CSS may cut it to "...", then what the row
// does. Built with the row rather than on hover, because the sidebar rebuilds its rows
// on every update and a rebuilt row under a still pointer never sees a mouseenter.
export function tabHint(tab, needle) {
  const lines = [tabName(tab)];
  if (tab.limited_until) lines.push(limitHint(tab));
  if (tab.status === "asleep") lines.push("Asleep to save memory: click to resume");
  if (tab.agent === "local") lines.push("Local: your own models, through offline-ai's router");
  if (tab.status === "no-models") lines.push("Its models are down: it starts once they answer");
  lines.push(
    needle ? "Right-click to mark for later" : "Right-click to mark for later; drag to reorder",
  );
  return lines.join("\n");
}

// The icon says where the PR stands; the text says which PR, and names any state the
// icon alone would leave a guess.
export function prChipFace(pr) {
  if (pr.state === "MERGED") return ["pr-merged", `PR #${pr.number} merged`];
  if (pr.state === "CLOSED") return ["pr-closed", `PR #${pr.number} closed`];
  if (pr.mergeable === "CONFLICTING") return ["conflict", `PR #${pr.number} conflicts`];
  return [CHECK_ICON[pr.checks] ?? "pr-open", `PR #${pr.number}`];
}

function prChip(pr, actions) {
  const chip = document.createElement("button");
  chip.type = "button";
  chip.className = `tab-chip pr ${pr.state.toLowerCase()} checks-${pr.checks}`;
  const [name, text] = prChipFace(pr);
  chip.append(icon(name), text);
  chip.title = pr.title;
  chip.addEventListener("click", (event) => {
    event.stopPropagation();
    actions.review(pr);
  });
  return chip;
}

export function shipChip(ship) {
  const refused = ship === "refused";
  const chip = span(`tab-chip ship ${ship}`, "");
  chip.append(icon("ship"), refused ? "ship refused" : "ship queued");
  chip.title = refused
    ? "The fix pass tried this intent and could not ship it"
    : "Waiting for the fix pass to open a PR";
  return chip;
}

// A worktree tab's session working in the main checkout: every tab of the project shares
// that folder, so its branch switches and edits land under all of them.
export function mainCheckoutChip() {
  const chip = span("tab-chip main-checkout", "");
  chip.append(icon("worktree"), "main checkout");
  chip.title =
    "This session left its worktree and works in the project's main checkout, which " +
    "every tab of the project shares. Ask it to move its work to a worktree.";
  return chip;
}

// The session went on at another of the user's PCs since this one had it. `ahead` is only
// there, so this tab can take it up; `diverged` is both, so the other opens beside it.
export function carryFace({ state, machine }) {
  if (state === "ahead") {
    return [`continued on ${machine}`, `Click to carry on here with what ${machine} saved`];
  }
  return [
    `also changed on ${machine}`,
    `This session went on here and on ${machine}. Click to open that one as a tab of its own`,
  ];
}

function carryChip(tab, actions) {
  const chip = document.createElement("button");
  chip.type = "button";
  chip.className = `tab-chip carry ${tab.carry.state}`;
  const [text, hint] = carryFace(tab.carry);
  chip.append(icon("terminal"), text);
  chip.title = tab.status === "working" ? "Its agent is working here: wait for its turn" : hint;
  chip.disabled = tab.carry.state === "ahead" && tab.status === "working";
  chip.addEventListener("click", (event) => {
    event.stopPropagation();
    chip.disabled = true;
    actions.carry(tab);
  });
  return chip;
}

// The PR or what stands in for it, then what can be done and what has been.
function tabChips(tab, actions) {
  const chips = [];
  if (tab.carry) chips.push(carryChip(tab, actions));
  if (tab.in_main_checkout) chips.push(mainCheckoutChip());
  if (tab.pr) chips.push(prChip(tab.pr, actions));
  else if (tab.ship) chips.push(shipChip(tab.ship));
  if (tab.land) chips.push(landButton(tab, actions.land));
  if (tab.gates.length) chips.push(gateIcons(tab.gates));
  return chips;
}

// A row's "x". `label` says what it does, or why it cannot when `disabled`.
export function closeButton(label, onClose, disabled = false) {
  const close = document.createElement("button");
  close.type = "button";
  close.className = "tab-close";
  close.title = label;
  close.setAttribute("aria-label", label);
  close.disabled = disabled;
  close.append(icon("close"));
  close.addEventListener("click", (event) => {
    event.stopPropagation();
    onClose();
  });
  return close;
}

function renderTab(tab, groupTabs, view, actions) {
  const row = document.createElement("div");
  row.className = tabClasses(tab, view.activeId);
  row.dataset.id = tab.id;
  // A filtered group shows only some of its tabs: a drop among them could not say where.
  const needle = needleOf(view.filter);
  row.title = tabHint(tab, needle);
  if (!needle) draggableTab(row, tab, groupTabs, actions);

  const main = span("tab-main", "");
  const line = span("tab-line", "");
  line.append(marked("tab-title", tabName(tab), needle), timeLabel(tab));
  main.append(line, span("tab-meta", tabMeta(tab)));
  const chips = tabChips(tab, actions);
  if (chips.length) {
    const holder = span("tab-chips", "");
    holder.append(...chips);
    main.append(holder);
  }

  const close = closeButton("Close tab", () => actions.close(tab.id));
  row.append(stateMark(stateIcon(tab)), main, close);
  row.addEventListener("click", () => actions.activate(tab.id));
  row.addEventListener("contextmenu", (event) => {
    event.preventDefault();
    actions.togglePark(tab.id);
  });
  return row;
}

function prMeta(pr) {
  const parts = [`#${pr.number}`];
  if (pr.draft) parts.push("draft");
  if (pr.mergeable === "CONFLICTING") parts.push("conflicts");
  if (pr.checks !== "none") parts.push(`checks ${pr.checks}`);
  if (pr.has_prompt) parts.push("prompt on disk");
  return parts.join(" · ");
}

function renderPr(pr, view, actions) {
  const row = document.createElement("div");
  const { reviewing } = view;
  const selected = reviewing?.repo === pr.repo && reviewing?.number === pr.number;
  row.className = `tab pr-row checks-${pr.checks}${selected ? " active" : ""}`;
  row.dataset.pr = pr.number;
  row.title = pr.title;
  const main = span("tab-main", "");
  main.append(marked("tab-title", pr.title, needleOf(view.filter)), span("tab-meta", prMeta(pr)));
  row.append(stateMark("pr-open"), main);
  row.addEventListener("click", () => actions.review(pr));
  return row;
}

function headButton(className, iconName, label, onClick) {
  const button = document.createElement("button");
  button.type = "button";
  button.className = className;
  button.title = label;
  button.setAttribute("aria-label", label);
  button.append(icon(iconName));
  button.addEventListener("click", (event) => {
    event.stopPropagation();
    onClick();
  });
  return button;
}

// What a folded group still says: how much is in it, and whether any of it wants the user.
function foldedSummary(entry) {
  const parts = [];
  if (entry.tabs.length) parts.push(`${entry.tabs.length}`);
  if (entry.carried.length) parts.push(`${entry.carried.length} elsewhere`);
  if (entry.prs.length) parts.push(`${entry.prs.length} PR`);
  const summary = span("group-count", parts.join(" · "));
  if (entry.tabs.some((tab) => !tab.parked && needsInput(tab))) {
    summary.classList.add("input");
    summary.title = "A session in here needs your input";
  } else if (entry.tabs.some((tab) => !tab.parked && attentionOf(tab) === "finished")) {
    summary.classList.add("finished");
    summary.title = "A session in here has finished";
  }
  return summary;
}

// The project's prompts and PRs today, or null on a day with neither. `today(name)` gives
// `{prompts, prs}`, `prs` null until GitHub has answered.
export function todayBadge(name, today) {
  const counts = today?.(name);
  if (!counts || (!counts.prompts && !counts.prs)) return null;
  const badge = span("group-today", "");
  badge.append(span("prompts", String(counts.prompts)));
  const words = [`${counts.prompts} prompt${counts.prompts === 1 ? "" : "s"}`];
  if (counts.prs !== null) {
    badge.append(span("prs", String(counts.prs)));
    words.push(`${counts.prs} PR${counts.prs === 1 ? "" : "s"}`);
  }
  badge.title = `Today in ${name}: ${words.join(" and ")}`;
  return badge;
}

// A group with nothing under its heading has nothing to fold: the heading is not a toggle.
export function foldable(entry) {
  return entry.tabs.length > 0 || entry.carried.length > 0 || entry.prs.length > 0;
}

// A group's close is for this PC's tabs and PRs. Another PC's tabs each have their own, so
// a group with nothing else has no close, and goes with the last of them.
export function closable(entry) {
  return entry.tabs.length > 0 || entry.prs.length > 0 || entry.carried.length === 0;
}

function renderHead(entry, folded, actions, view) {
  const head = document.createElement("div");
  head.className = "group-head";
  head.title = `${entry.path}\nDrag to reorder`;

  // The chevron's room is kept when it is hidden, so every group's name lines up.
  const fold = span("group-fold", "");
  fold.append(icon("chevron"));
  if (foldable(entry)) {
    head.setAttribute("role", "button");
    head.setAttribute("aria-expanded", String(!folded));
    head.addEventListener("click", () => actions.toggleGroup(entry.path));
  } else {
    head.classList.add("empty");
    fold.classList.add("empty");
  }
  head.append(fold, marked("group-name", entry.name, needleOf(view.filter)));
  const badge = todayBadge(entry.name, view.today);
  if (badge) head.append(badge);
  if (folded) head.append(foldedSummary(entry));
  const closeLabel = entry.tabs.length
    ? `Close every session in ${entry.name}`
    : `Remove ${entry.name}`;
  head.append(
    headButton("group-add", "add", `New session in ${entry.name}`, () => actions.newInFolder(entry)),
  );
  if (closable(entry)) {
    head.append(headButton("group-close", "close", closeLabel, () => actions.closeGroup(entry)));
  }
  return head;
}

function renderGroup(entry, paths, view, actions) {
  const section = document.createElement("section");
  // A match is never hidden in a folded group: filtering opens every group it shows.
  const folded = !needleOf(view.filter) && foldable(entry) && view.folded.has(entry.path);
  section.className = folded ? "group folded" : "group";
  section.dataset.project = entry.name;
  section.dataset.path = entry.path;
  const head = renderHead(entry, folded, actions, view);
  draggableGroup(section, head, entry, paths, actions);
  section.append(head);
  if (!folded) {
    section.append(
      ...entry.tabs.map((tab) => renderTab(tab, entry.tabs, view, actions)),
      ...entry.carried.map((session) => actions.carriedRow(session)),
      ...entry.prs.map((pr) => renderPr(pr, view, actions)),
    );
  }
  return section;
}

function noMatches(query) {
  const note = document.createElement("p");
  note.id = "no-matches";
  note.textContent = `Nothing matches "${query.trim()}"`;
  return note;
}

// A hidden group stays hidden only while it holds nothing but PRs: a session opened there
// brings it back. A kept group is never hidden: closing one is what stops keeping it. One
// with another PC's sessions shows those alone, as nothing else says they are open.
export function visibleGroups(tabs, prs, hidden, order = [], kept = [], carried = []) {
  return groupItems(tabs, prs, order, kept, carried).flatMap((entry) => {
    if (entry.tabs.length || !hidden.has(entry.path)) return [entry];
    return entry.carried.length ? [{ ...entry, prs: [] }] : [];
  });
}

// `view` says what is on stage: the active tab, any PR being reviewed over it, which groups
// are folded (a Set of paths), which are hidden, and which are kept with no tab
// (`{path, name}` each), `today(name)`, a project's counts for today, `carried`, the
// sessions open on the user's other PCs, and `filter`, what the user typed in the filter
// box. `order` is how the user arranged them.
export function renderSidebar(container, tabs, prs, view, actions, order = []) {
  const scroll = container.scrollTop;
  const entries = visibleGroups(tabs, prs, view.hidden, order, view.kept ?? [], view.carried);
  // Every group's path, shown or not, so a group dragged while filtering keeps the rest
  // where they were.
  const paths = entries.map((entry) => entry.path);
  const shown = filterGroups(entries, view.filter);
  const children = shown.map((entry) => renderGroup(entry, paths, view, actions));
  if (!shown.length && entries.length && needleOf(view.filter)) {
    children.push(noMatches(view.filter));
  }
  container.replaceChildren(...children);
  container.scrollTop = scroll;
}
