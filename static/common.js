// Option colours come from the game config (team colours); fall back to the peacock palette.
const PALETTE = ["#0089d0", "#cc004c", "#fcb711", "#0db14b", "#6460aa", "#f37021"];
const optColor = (m, i) => (m.colors && m.colors[i]) || PALETTE[i % PALETTE.length];

// Broadcast captions: [[start, end, text], ...] keyed to the video clock.
let CAPTIONS = [];
async function loadCaptions(url) {
  if (!url || CAPTIONS.length) return;
  try { CAPTIONS = (await (await fetch(url)).json()).cues || []; } catch {}
}
function captionAt(t, n = 2) {
  let i = -1;
  for (let k = 0; k < CAPTIONS.length && CAPTIONS[k][0] <= t; k++) i = k;
  if (i < 0 || t > CAPTIONS[i][1] + 1.5) return [];
  return CAPTIONS.slice(Math.max(0, i - n + 1), i + 1).map((c) => c[2]);
}

// Points, never money.
const pts = (n) => Math.round(Number(n)).toLocaleString("en-US") + " pts";
const sponsorTag = (sp) => (sp ? `<span class="spon">Presented by <b style="--sc:${sp.color || "#fff"}">${esc(sp.name)}</b></span>` : "");

const fmtTime = (s) => {
  s = Math.max(0, Math.floor(s));
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
};

const esc = (s) =>
  String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c]);

function toast(msg, ms = 2600) {
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = msg;
  document.body.appendChild(el);
  setTimeout(() => el.remove(), ms);
}

// WebSocket with auto-reconnect. onOpen runs on every (re)connect.
function connect(path, { onOpen, onMessage }) {
  const api = { ws: null, send: (m) => api.ws && api.ws.readyState === 1 && api.ws.send(JSON.stringify(m)) };
  const go = () => {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    api.ws = new WebSocket(`${proto}://${location.host}${path}`);
    api.ws.onopen = () => onOpen && onOpen();
    api.ws.onmessage = (e) => onMessage(JSON.parse(e.data));
    api.ws.onclose = () => setTimeout(go, 1000);
  };
  go();
  return api;
}

// Mirror of the server's payout weighting, for live display.
const weightNow = (m, t, bonus) => {
  const e = Math.min(1, Math.max(0, (m.lock_at - t) / (m.lock_at - m.open_at)));
  return 1 + bonus * e;
};
