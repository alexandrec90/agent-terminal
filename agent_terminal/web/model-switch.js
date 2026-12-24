// This PC's own model, and the button that turns it on or off: in the sidebar, where a
// model left on is seen, and in the new-session dialog, where one that is off is missed.
// Hidden on a PC that runs none.

const STATES = {
  off: "Local model: off",
  starting: "Local model: loading, which takes a few minutes…",
  on: "Local model: on",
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

  set({ available, state, busy, error }) {
    for (const root of this.roots) {
      root.hidden = !available;
      root.dataset.state = state;
      root.replaceChildren(...this.parts(state, busy, error));
    }
  }

  parts(state, busy, error) {
    if (busy) return [span("Local model: waiting for Windows' permission…")];
    const text = error ? `${STATES[state]}. ${error}` : STATES[state];
    const button = document.createElement("button");
    button.type = "button";
    button.className = "app-action";
    button.textContent = state === "off" ? "Turn on" : "Turn off";
    button.title =
      state === "off"
        ? "Loads the model into this PC's memory. Windows asks for permission."
        : "Frees the memory the model holds. Windows asks for permission.";
    button.addEventListener("click", () => this.turn(state === "off"));
    return [span(text), button];
  }
}
