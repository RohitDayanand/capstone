"""Watch-party live predictions over a streamed sports highlight reel.

The host page plays the video (a YouTube embed or a direct video file) and
reports its playhead to the server. Markets open, lock and settle based on that
playhead, so the host's video is the single clock for everyone. Players sign in
from their phones with the party code and a name. Picks are free; correct calls earn points.
Predictions are presented by (fictional) corporate sponsors; no money is involved.
"""

import asyncio
import json
import os
import random
import secrets
import time
import urllib.request
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).parent
STATIC = ROOT / "static"
LOCAL_VIDEO = ROOT / "media" / "fight.webm"  # optional local copy; avoids buffering from Wikimedia
GAME = json.loads((ROOT / os.environ.get("GAME_FILE", "game.json")).read_text())
HOST_KEY = os.environ.get("HOST_KEY") or secrets.token_urlsafe(6)
PUBLIC_URL = os.environ.get("PUBLIC_URL", "").rstrip("/")

# Highlight reel: GAME["reel"] lists [from, to] cuts of the source video, played back to back.
# The game clock then runs in reel seconds; markets outside the cut are dropped. FULL_GAME=1 plays it all.
REEL = None if os.environ.get("FULL_GAME") else GAME.get("reel")


def source_to_reel(s: float) -> float | None:
    off = 0.0
    for a, b in REEL:
        if a <= s <= b:
            return off + (s - a)
        off += b - a
    return None


if REEL:
    kept = []
    for m in GAME["markets"]:
        ts = [source_to_reel(m[k]) for k in ("open_at", "lock_at", "reveal_at")]
        if None not in ts:
            kept.append({**m, "open_at": ts[0], "lock_at": ts[1], "reveal_at": ts[2]})
    GAME["markets"] = kept

# A correct call earns BASE_POINTS x (1 + EARLY_BONUS x earliness): 100 at the buzzer, 300 the moment picks open.
BASE_POINTS = 100
EARLY_BONUS = 2.0

STATUS_ORDER = ["upcoming", "open", "locked", "settled"]


@dataclass
class Player:
    id: str
    token: str
    name: str
    bettor_no: int
    balance: float = 0.0
    sockets: set = field(default_factory=set)

    def public(self):
        return {
            "id": self.id,
            "name": self.name,
            "bettor_no": self.bettor_no,
            "balance": round(self.balance, 2),
            "online": bool(self.sockets),
        }


@dataclass
class Bet:
    player_id: str
    option: int
    stake: float
    t: float  # video time the bet landed
    earliness: float  # 0 = right at lock, 1 = the instant the market opened
    payout: float = 0.0


class Game:
    def __init__(self):
        self.pin = f"{random.randint(0, 999999):06d}"
        self.players: dict[str, Player] = {}
        self.by_token: dict[str, Player] = {}
        self.hosts: set[WebSocket] = set()
        self.next_bettor = 101
        self.reset_round()

    def reset_round(self):
        self.t_ref = 0.0
        self.wall_ref = time.monotonic()
        self.playing = False
        self.status = {m["id"]: "upcoming" for m in GAME["markets"]}
        self.bets: dict[str, list[Bet]] = {m["id"]: [] for m in GAME["markets"]}
        for p in self.players.values():
            p.balance = GAME["starting_points"]

    # --- clock -----------------------------------------------------------
    def now(self) -> float:
        if self.playing:
            return self.t_ref + (time.monotonic() - self.wall_ref)
        return self.t_ref

    def set_clock(self, t: float, playing: bool):
        self.t_ref = float(t)
        self.wall_ref = time.monotonic()
        self.playing = bool(playing)

    # --- markets ---------------------------------------------------------
    def advance(self) -> list[str]:
        """Move markets forward based on the playhead. Status never goes backwards,
        so scrubbing back can't reopen a locked market."""
        t = self.now()
        changed = []
        for m in GAME["markets"]:
            cur = self.status[m["id"]]
            target = "upcoming"
            if t >= m["reveal_at"]:
                target = "settled"
            elif t >= m["lock_at"]:
                target = "locked"
            elif t >= m["open_at"]:
                target = "open"
            if STATUS_ORDER.index(target) > STATUS_ORDER.index(cur):
                if target == "settled":
                    self.settle(m)
                self.status[m["id"]] = target
                changed.append(m["id"])
        return changed

    def settle(self, m):
        # Points only go up: a correct call earns BASE_POINTS x early weight, a miss earns nothing.
        for b in self.bets[m["id"]]:
            b.payout = round(BASE_POINTS * (1 + EARLY_BONUS * b.earliness)) if b.option == m["answer"] else 0
            self.players[b.player_id].balance += b.payout

    def place_bet(self, p: Player, market_id: str, option: int, stake: float = 0) -> str | None:
        m = next((m for m in GAME["markets"] if m["id"] == market_id), None)
        if m is None:
            return "Unknown prediction."
        if self.status[market_id] != "open":
            return "Picks are closed for this one."
        if any(b.player_id == p.id for b in self.bets[market_id]):
            return "You already picked."
        if option not in range(len(m["options"])):
            return "Pick an option."
        t = self.now()
        span = m["lock_at"] - m["open_at"]
        earliness = max(0.0, min(1.0, (m["lock_at"] - t) / span))
        self.bets[market_id].append(Bet(p.id, option, 0, t, earliness))  # picks are free
        return None

    # --- views -----------------------------------------------------------
    def market_view(self, m, for_player: Player | None = None, host=False):
        st = self.status[m["id"]]
        bets = self.bets[m["id"]]
        v = {
            "id": m["id"],
            "question": m["question"],
            "options": m["options"],
            "colors": m.get("colors"),
            "sponsor": m.get("sponsor"),
            "open_at": m["open_at"],
            "lock_at": m["lock_at"],
            "reveal_at": m["reveal_at"],
            "status": st,
            "pot": round(sum(b.stake for b in bets), 2),
            "n_bets": len(bets),
        }
        if host or st == "settled":
            v["counts"] = [sum(1 for b in bets if b.option == i) for i in range(len(m["options"]))]
        if st == "settled":
            v["answer"] = m["answer"]
            v["reveal_text"] = m.get("reveal_text", "")
            ranked = sorted(bets, key=lambda b: b.payout - b.stake, reverse=True)
            v["results"] = [
                {
                    "name": self.players[b.player_id].name,
                    "bettor_no": self.players[b.player_id].bettor_no,
                    "option": b.option,
                    "stake": b.stake,
                    "payout": b.payout,
                    "earliness": round(b.earliness, 3),
                }
                for b in ranked
            ]
        if for_player:
            mine = next((b for b in bets if b.player_id == for_player.id), None)
            if mine:
                v["my_bet"] = {
                    "option": mine.option,
                    "stake": mine.stake,
                    "earliness": round(mine.earliness, 3),
                    "payout": mine.payout if st == "settled" else None,
                }
        return v

    def sponsor_points(self, p: Player):
        """One player's points broken down by the sponsor of each prediction, in game order."""
        out: dict[str, dict] = {}
        for m in GAME["markets"]:
            sp = m.get("sponsor") or {"name": "NBC Sports", "color": "#0a4cc2"}
            e = out.setdefault(sp["name"], {"name": sp["name"], "color": sp.get("color"), "points": 0, "picks": 0, "correct": 0, "settled": 0, "total": 0})
            e["total"] += 1
            b = next((b for b in self.bets[m["id"]] if b.player_id == p.id), None)
            if b:
                e["picks"] += 1
            if self.status[m["id"]] == "settled":
                e["settled"] += 1
                if b and b.payout:
                    e["points"] += b.payout
                    e["correct"] += 1
        return list(out.values())

    def sponsor_totals(self):
        """Host view: points each sponsor handed out, and its top fan."""
        out: dict[str, dict] = {}
        for m in GAME["markets"]:
            sp = m.get("sponsor") or {"name": "NBC Sports", "color": "#0a4cc2"}
            e = out.setdefault(sp["name"], {"name": sp["name"], "color": sp.get("color"), "points": 0, "picks": 0, "by_player": {}})
            for b in self.bets[m["id"]]:
                e["picks"] += 1
                if b.payout:
                    e["points"] += b.payout
                    e["by_player"][b.player_id] = e["by_player"].get(b.player_id, 0) + b.payout
        for e in out.values():
            bp = e.pop("by_player")
            top = max(bp, key=bp.get) if bp else None
            e["top"] = {"name": self.players[top].name, "points": bp[top]} if top in self.players else None
        return list(out.values())

    def leaderboard(self):
        ps = sorted(self.players.values(), key=lambda p: p.balance, reverse=True)
        return [p.public() for p in ps]

    def host_state(self, lb=None):
        return {
            "type": "state",
            "pin": self.pin,
            "t": self.now(),
            "playing": self.playing,
            "game": {
                **{k: GAME.get(k) for k in ("title", "short_title", "teams", "youtube_id", "captions_url", "video_credit", "starting_points", "presenting_sponsor")},
                "reel": REEL,
                "video_url": "/media/fight.webm" if LOCAL_VIDEO.exists() else GAME.get("video_url"),
            },
            "early_bonus": EARLY_BONUS,
            "base_points": BASE_POINTS,
            "markets": [self.market_view(m, host=True) for m in GAME["markets"]],
            "players": [p.public() for p in self.players.values()],
            "sponsors": self.sponsor_totals(),
            "leaderboard": lb if lb is not None else self.leaderboard(),
            "join_url": join_url(self.pin),
        }

    def player_state(self, p: Player, lb=None):
        return {
            "type": "state",
            "t": self.now(),
            "playing": self.playing,
            "title": GAME["title"],
            "teams": GAME.get("teams"),
            "presenting_sponsor": GAME.get("presenting_sponsor"),
            "captions_url": GAME.get("captions_url"),
            "early_bonus": EARLY_BONUS,
            "base_points": BASE_POINTS,
            "me": p.public(),
            "rank": next((i + 1 for i, x in enumerate(lb or []) if x["id"] == p.id), None),
            "n_players": len(self.players),
            "markets": [self.market_view(m, for_player=p) for m in GAME["markets"]],
            "by_sponsor": self.sponsor_points(p),
            "leaderboard": (lb if lb is not None else self.leaderboard())[:10],
        }

    # --- fan-out ---------------------------------------------------------
    async def broadcast(self):
        # Sort the leaderboard once per push, not once per phone.
        lb = self.leaderboard()
        await asyncio.gather(
            *(safe_send(ws, self.host_state(lb)) for ws in list(self.hosts)),
            *(safe_send(ws, self.player_state(p, lb)) for p in self.players.values() for ws in list(p.sockets)),
        )

    async def tick(self):
        """Cheap clock sync so countdowns stay honest between full state pushes."""
        msg = {"type": "tick", "t": self.now(), "playing": self.playing}
        await asyncio.gather(*(safe_send(ws, msg) for p in self.players.values() for ws in list(p.sockets)))


async def safe_send(ws: WebSocket, msg):
    try:
        await ws.send_json(msg)
    except Exception:
        pass


_ngrok_cache: dict = {"url": None, "at": 0.0}


def detect_ngrok() -> str | None:
    """If an ngrok agent is running locally, use its public URL for the join link."""
    if time.monotonic() - _ngrok_cache["at"] < 10:
        return _ngrok_cache["url"]
    url = None
    try:
        with urllib.request.urlopen("http://127.0.0.1:4040/api/tunnels", timeout=0.3) as r:
            tunnels = json.load(r).get("tunnels", [])
            url = next((t["public_url"] for t in tunnels if t["public_url"].startswith("https")), None)
    except Exception:
        pass
    _ngrok_cache.update(url=url, at=time.monotonic())
    return url


def join_url(pin: str) -> str | None:
    base = PUBLIC_URL or detect_ngrok()
    return f"{base}/play?pin={pin}" if base else None


game = Game()


@asynccontextmanager
async def lifespan(app):
    async def loop():
        n = 0
        while True:
            await asyncio.sleep(0.25)
            n += 1
            if game.advance():
                await game.broadcast()
            elif n % 2 == 0:
                await game.tick()

    task = asyncio.create_task(loop())
    print(f"\n  Host screen:  http://localhost:{os.environ.get('PORT', '8000')}/?key={HOST_KEY}\n  Game PIN:     {game.pin}\n", flush=True)
    yield
    task.cancel()


app = FastAPI(lifespan=lifespan)


@app.middleware("http")
async def no_cache_pages(request, call_next):
    # Pages and scripts are tiny; always revalidate so edits show up on refresh.
    resp = await call_next(request)
    if "/media" not in request.url.path:
        resp.headers["Cache-Control"] = "no-cache"
    return resp


app.mount("/static", StaticFiles(directory=STATIC), name="static")
(ROOT / "media").mkdir(exist_ok=True)
app.mount("/media", StaticFiles(directory=ROOT / "media"), name="media")
# Scripted football (soccer) walkthrough for presentations: /football/ (add ?t=21 to jump to a moment).
app.mount("/football", StaticFiles(directory=ROOT / "football-demo", html=True), name="football")


@app.get("/")
async def index(key: str = ""):
    if key == HOST_KEY:
        return FileResponse(STATIC / "host.html")
    return FileResponse(STATIC / "landing.html")


@app.get("/play")
async def play():
    return FileResponse(STATIC / "play.html")


@app.get("/healthz")
async def healthz():
    return JSONResponse({"ok": True})


@app.websocket("/ws/host")
async def ws_host(ws: WebSocket, key: str = ""):
    await ws.accept()
    if key != HOST_KEY:
        await ws.send_json({"type": "error", "message": "Bad host key."})
        await ws.close()
        return
    game.hosts.add(ws)
    await ws.send_json(game.host_state())
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "clock":
                was_playing = game.playing
                game.set_clock(msg.get("t", 0), msg.get("playing", False))
                changed = game.advance()
                if changed or was_playing != game.playing or msg.get("seek"):
                    await game.broadcast()
            elif kind == "reset":
                game.reset_round()
                await game.broadcast()
            elif kind == "kick":
                p = game.players.pop(msg.get("player_id"), None)
                if p:
                    game.by_token.pop(p.token, None)
                    for s in list(p.sockets):
                        await safe_send(s, {"type": "kicked"})
                    await game.broadcast()
    except WebSocketDisconnect:
        pass
    finally:
        game.hosts.discard(ws)


@app.websocket("/ws/play")
async def ws_play(ws: WebSocket):
    await ws.accept()
    me: Player | None = None
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")

            if kind == "hello":
                p = game.by_token.get(msg.get("token") or "")
                if p:
                    me = p
                    me.sockets.add(ws)
                    await ws.send_json({"type": "welcome", "token": me.token})
                    await game.broadcast()
                else:
                    await ws.send_json({"type": "need_join"})

            elif kind == "join":
                if str(msg.get("pin", "")).strip() != game.pin:
                    await ws.send_json({"type": "error", "message": "Wrong game PIN."})
                    continue
                name = " ".join(str(msg.get("name", "")).split())[:32]
                if not name:
                    await ws.send_json({"type": "error", "message": "Pick a fan name."})
                    continue
                if any(p.name.lower() == name.lower() for p in game.players.values()):
                    await ws.send_json({"type": "error", "message": "That nickname is taken."})
                    continue
                me = Player(secrets.token_hex(4), secrets.token_urlsafe(16), name, game.next_bettor,
                            balance=GAME["starting_points"])
                game.next_bettor += 1
                me.sockets.add(ws)
                game.players[me.id] = me
                game.by_token[me.token] = me
                await ws.send_json({"type": "welcome", "token": me.token})
                await game.broadcast()

            elif me is None:
                await ws.send_json({"type": "need_join"})

            elif kind == "bet":
                try:
                    err = game.place_bet(me, msg.get("market"), int(msg.get("option", -1)), msg.get("stake", 0))
                except (TypeError, ValueError):
                    err = "Invalid bet."
                if err:
                    await ws.send_json({"type": "error", "message": err})
                else:
                    await game.broadcast()
    except WebSocketDisconnect:
        pass
    finally:
        if me:
            me.sockets.discard(ws)
            await game.broadcast()


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", "8000")))
