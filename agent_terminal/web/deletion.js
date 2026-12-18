// Deleting a project from the new-session dialog: the backend's account of what deleting
// it would lose is confirmed first, then devkit retires it and the folder goes to the
// Recycle Bin. A refusal devkit can be overruled on is offered as "Delete anyway".

import { confirmAction } from "./confirm.js";

export class ProjectDeletion {
  // `shown()` is whether the dialog is open; `say(text, progress)` is its message line;
  // `gone(path)` hears that the project at `path` was deleted.
  constructor({ remove, shown, say, gone }) {
    this.remove = remove;
    this.shown = shown;
    this.say = say;
    this.gone = gone;
  }

  run(message, force) {
    this.say(`Retiring and deleting ${message.name}…`, true);
    this.remove(message.requested, force);
  }

  // The backend's account of what deleting a project would lose; asked before every delete.
  setDeletion(message) {
    if (!this.shown()) return;
    if (message.error) {
      this.say(message.error);
      return;
    }
    const lines = [`Move ${message.name} to the Recycle Bin?`];
    if (message.risks.length) lines.push("Only on this machine:", ...message.risks);
    else lines.push("Everything in it is pushed to a remote.");
    const retire = message.retire ?? { steps: [], notes: [] };
    if (retire.steps.length) {
      lines.push("First, devkit's retire-project.py will:", ...retire.steps.map((s) => `• ${s}`));
    }
    lines.push(...retire.notes);
    confirmAction(lines, "Delete", () => this.run(message, false));
  }

  setDeleted(message) {
    if (!this.shown()) return;
    if (message.error && message.can_force) {
      // devkit's registry gate: unpushed work or a live box. Its words, then a choice.
      const lines = [
        `devkit refused to retire ${message.name}:`,
        message.error,
        "Delete anyway retires it over that (--force), then moves the folder to the Recycle Bin.",
      ];
      confirmAction(lines, "Delete anyway", () => this.run(message, true));
      this.say(message.error);
      return;
    }
    if (message.error) {
      this.say(message.error);
      return;
    }
    this.say("");
    this.gone(message.requested);
  }
}
