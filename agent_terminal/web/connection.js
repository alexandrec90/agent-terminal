// The one socket to the backend: JSON messages, both ways, for everything.

// A socket that closes before it ever opened is tried again, a bounded number of times
// with a growing gap. Without this one refused handshake left the page blank for good:
// nothing had connected, so nothing could tell the app, and its log stayed empty.
const OPEN_TRIES = 10;
const RETRY_GAP_MS = 250;

export function connect(onMessage, onOpen) {
  const token = new URLSearchParams(location.search).get("token");
  const url = `ws://${location.host}/ws?token=${encodeURIComponent(token)}`;
  let socket = null;
  let opened = false;
  let tries = 0;

  function open() {
    tries += 1;
    socket = new WebSocket(url);
    socket.addEventListener("open", () => {
      opened = true;
      onOpen();
    });
    socket.addEventListener("message", (event) => onMessage(JSON.parse(event.data)));
    socket.addEventListener("close", () => {
      if (!opened && tries < OPEN_TRIES) setTimeout(open, RETRY_GAP_MS * tries);
    });
  }

  open();
  return (message) => {
    if (socket.readyState === WebSocket.OPEN) {
      socket.send(JSON.stringify(message));
    }
  };
}
