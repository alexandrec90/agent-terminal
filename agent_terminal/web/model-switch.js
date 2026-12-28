// The user's own model, the PC it is on, and the button that turns it on or off: in the
// sidebar, where a model left on is seen, and in the new-session dialog, where one that is
// off is missed. Hidden when the router lists none that can be switched.

const STATES = {
  off: "off",
  starting: "loading, which takes a few minutes…",
  on: "on",
  unreachable: "that PC cannot be reached. It may be off, asleep or not on Tailscale",
};

function span(text) {
  const node = document.createElement("span");
  node.className = "app-text";
  node.textContent = text;
  return node;
}

export class ModelSwitch {
  constructor(roots, turn) {
    this.roots = [...roots];
    this.turn = turn;
  }

  set(message) {
    for (const root of this.roots) {
      root.hidden = !message.available;
      root.dataset.state = message.state;
      root.replaceChildren(...this.parts(message));
    }
  }

  // `busy` is what the model is being turned, "on" or "off", or empty.
  parts({ pc, state, busy, error }) {
    const name = `Local model on ${pc}`;
    if (busy) return [span(`${name}: turning ${busy}…`)];
    const text = span(`${name}: ${STATES[state]}${error ? `. ${error}` : ""}`);
    // Switching it goes through that PC.
    if (state === "unreachable") return [text];
    const off = state === "off";
    const button = document.createElement("button");
    button.type = "button";
    button.className = "app-action";
    button.textContent = off ? "Turn on" : "Turn off";
    button.title = off
      ? `Loads the model into ${pc}'s memory.`
      : `Frees the memory the model holds on ${pc}.`;
    button.addEventListener("click", () => this.turn(off));
    return [text, button];
  }
}
