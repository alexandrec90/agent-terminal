// The one confirmation dialog, for anything that cannot be taken back: a merge, closing a
// group's sessions, deleting a project. Cancel, Escape or a click outside does nothing.

const dialog = document.getElementById("confirm");
const text = document.getElementById("confirm-text");
const ok = document.getElementById("confirm-ok");
let pending = null;

// Cleared here, never on the dialog's `close` event: that event is queued, not fired, by
// `close()`, so one from a cancel landed after the next `confirmAction` and cleared *its*
// action; OK then closed the dialog and did nothing. Seen on the hosted runner as a group
// that a cancel, a reopen and an OK left open. Only OK reads `pending`, and the dialog
// opens only through `confirmAction`, which sets it, so a stale one is never run.
document.getElementById("confirm-cancel").addEventListener("click", () => {
  pending = null;
  dialog.close();
});
ok.addEventListener("click", () => {
  const run = pending;
  pending = null;
  dialog.close();
  run?.();
});

// `lines` is a string or several; each is its own paragraph, and only ever text.
export function confirmAction(lines, label, run) {
  const paragraphs = [lines].flat().map((line) => {
    const paragraph = document.createElement("p");
    paragraph.textContent = line;
    return paragraph;
  });
  text.replaceChildren(...paragraphs);
  ok.textContent = label;
  pending = run;
  dialog.showModal();
}
