// The vendored scripts `index.html` loads before the modules, and the global each defines.
// One that never ran left the page blank for good: `terminals.js` threw on a missing
// `Terminal`, and the page never asked for its state. A classic script that fails to load
// or to parse does so before `errors.js` is listening, so nothing said which or why.
// Seen on the hosted Windows runner for `vendor/xterm.js`, a few times in fifty launches.
//
// So check here, before any module reads them: report what is missing with what the
// browser recorded of its request, and load the page again, a bounded number of times.

import { reportProblem } from "./errors.js";

const VENDORED = {
  "vendor/xterm.js": "Terminal",
  "vendor/addon-fit.js": "FitAddon",
  "vendor/addon-webgl.js": "WebglAddon",
  "vendor/addon-web-links.js": "WebLinksAddon",
  "vendor/addon-unicode11.js": "Unicode11Addon",
};

const MAX_RELOADS = 5;
const RELOAD_GAP_MS = 200;
const TRIES_KEY = "agent-terminal:vendor-reloads";
const NOTE_KEY = "agent-terminal:vendor-note";

// What the browser recorded of fetching `src`: whether it was asked for at all, its
// status and its size, which tell a failed request from a cut-short or unparsable one.
function fetched(src) {
  const url = new URL(src, document.baseURI).href;
  const entry = performance.getEntriesByName(url).at(-1);
  if (!entry) return `${src} (never requested)`;
  const status = entry.responseStatus ?? "?";
  // `transferSize` 0 is a copy from the cache, which a reload would only get again.
  return `${src} (status ${status}, ${entry.decodedBodySize} bytes, ${entry.transferSize} transferred)`;
}

const missing = Object.entries(VENDORED)
  .filter(([, name]) => !window[name])
  .map(([src]) => fetched(src));
const tries = Number(sessionStorage.getItem(TRIES_KEY) || 0);

if (missing.length === 0) {
  // A reload that got the page going says why it was needed, once the socket is open.
  const note = sessionStorage.getItem(NOTE_KEY);
  sessionStorage.removeItem(TRIES_KEY);
  sessionStorage.removeItem(NOTE_KEY);
  if (note) reportProblem(`${note}; loaded after ${tries} reload(s)`);
} else {
  const what = `vendored scripts did not run: ${missing.join("; ")}`;
  // This module has dealt with it: the watchdog in `index.html` must not count it again.
  window.__agentTerminalHandled = true;
  if (tries < MAX_RELOADS) {
    sessionStorage.setItem(TRIES_KEY, String(tries + 1));
    sessionStorage.setItem(NOTE_KEY, what);
    setTimeout(() => location.reload(), RELOAD_GAP_MS * (tries + 1));
  }
  // Thrown, so no module after this one runs on a page without its scripts.
  throw new Error(tries < MAX_RELOADS ? `${what}; reloading` : `${what}; gave up after ${tries} reloads`);
}
