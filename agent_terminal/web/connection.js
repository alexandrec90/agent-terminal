// The one socket to the backend: JSON messages, both ways, for everything.

// A socket that closes before it ever opened is tried again, a bounded number of times
// with a growing gap. Without this one refused handshake left the page blank for good:
// nothing had connected, so nothing could tell the app, and its log stayed empty.
//
// One that had opened is tried again for as long as the page lives. Chromium closes every
// socket when the PC sleeps, loopback ones too, and a page that did not reconnect looked
// alive with nothing behind it: the new-session dialog waited for good on a list it had
// never managed to ask for.
const OPEN_TRIES = 10;
const RETRY_GAP_MS = 250;
const MAX_RETRY_GAP_MS = 2000;
// What the user did while reconnecting is sent once connected, up to this many messages.
const MAX_HELD = 1000;

// `onOpen` runs each time the socket opens, before anything held is sent.
export function connect(onMessage, onOpen) {
  const token = new URLSearchParams(location.search).get("token");
  const url = `ws://${location.host}/ws?token=${encodeURIComponent(token)}`;
  const held = [];
  let socket = null;
  let opened = false;
  let tries = 0;

  function send(message) {
    if (socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify(message));
    } else if (opened && held.length < MAX_HELD) {
      held.push(message);
    }
  }

  function open() {
    tries += 1;
    socket = new WebSocket(url);
    socket.addEventListener("open", () => {
      opened = true;
      tries = 0;
      onOpen();
      held.splice(0).forEach(send);
    });
    socket.addEventListener("message", (event) => onMessage(JSON.parse(event.data)));
    socket.addEventListener("close", () => {
      if (!opened && tries >= OPEN_TRIES) return;
      setTimeout(open, Math.min(RETRY_GAP_MS * Math.max(tries, 1), MAX_RETRY_GAP_MS));
    });
  }

  open();
  return send;
}
