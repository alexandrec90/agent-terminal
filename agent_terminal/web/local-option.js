// The new-session dialog's Local choice, greyed out while no model of the user's own is
// running. The backend is asked as the dialog opens and again while it stays open, so a
// model started meanwhile brings the choice back. Until an answer comes, the last one stands.

const ASK_AGAIN_MS = 5000;
const OFFERED = "Your own models, through offline-ai's router";

export class LocalOption {
  // `fellBack` is called when Local was chosen and could no longer be: Claude is then.
  constructor(requests, isOpen, fellBack) {
    this.requests = requests;
    this.isOpen = isOpen;
    this.fellBack = fellBack;
    this.reported = null;
    this.input = document.querySelector('input[name="agent"][value="local"]');
    this.fallback = document.querySelector('input[name="agent"][value="claude"]');
    this.label = this.input.closest("label");
  }

  open() {
    this.reported = null;
    this.ask();
  }

  ask() {
    clearTimeout(this.timer);
    this.requests.askLocalModels();
  }

  set(message) {
    this.input.disabled = !message.ok;
    this.label.title = message.ok ? OFFERED : `Local models are off. ${message.problem}`;
    if (!message.ok && this.input.checked) {
      this.fallback.checked = true;
      this.fellBack();
    }
    if (!this.isOpen()) return;
    this.report(message.answered_by);
    clearTimeout(this.timer);
    this.timer = setTimeout(() => {
      if (this.isOpen()) this.ask();
    }, ASK_AGAIN_MS);
  }

  // What the user sees, for the app's log: once per opening, and when it changes.
  report(answeredBy) {
    if (this.reported === answeredBy) return;
    this.reported = answeredBy;
    this.requests.localOptionShown(answeredBy, !this.input.disabled);
  }
}
