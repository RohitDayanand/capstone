# NBC Sports Watch Party

Live predictions over a streamed football highlight reel. The host screen streams the game (a YouTube embed, or any direct video file) with NBC-style graphics and live captions. Fans sign in on their phones with the party code and get $1,000 of play money. Before key plays a prediction opens; when the play happens, the people who called it split the pot, and whoever called it **earliest** gets the biggest share.

The default game is NBC Sports' official highlights of No. 1 Miami at No. 11 Notre Dame (Nov 7, 2026), [YouTube TBVPzx6iB14](https://www.youtube.com/watch?v=TBVPzx6iB14), with six predictions timed to the broadcast. Captions come from YouTube's automatic transcription of the call (`static/captions-mia-nd.json`). The original 1931 boxing game is still in `fight.json` (`GAME_FILE=fight.json`).

NFL highlights can't be used: the NFL blocks its videos from playing in embeds on other sites (YouTube error 150), including official team and league uploads.

## Run it

```bash
uv sync
./demo.sh          # local server + public ngrok tunnel, prints the host URL
```

Open the printed host URL (`http://localhost:8000/?key=…`) on the big screen. When ngrok is running, the join link and QR code on the host screen point to the public ngrok URL, so anyone can scan in.

Without ngrok: `uv run python server.py` and players join on the same Wi-Fi at `http://<your-LAN-IP>:8000/play`.

## How the money works

- Signing in (party code, any email and password, display name) credits **$1,000** of play money. The password never leaves the phone.
- Each bet is one pick and one stake. You can't change it after you place it.
- All stakes go into the pot. At the reveal, winners split the **whole pot**, weighted by `stake × (1 + 2 × earliness)`:
  - `earliness` is 1 the moment betting opens and 0 at lock.
  - So the earliest correct bet counts 3×, and a last-second correct bet counts 1×.
- If nobody is right, everyone gets their stake back.

Example: Ana bets $100 early, Ben bets $100 late, and both are right. Cat bets $200 on the wrong side. The pot is $400. Ana gets $284.58 and Ben gets $115.42.

## The game clock

The host's video is the only clock. The host page reports its playhead about twice a second, and the server opens, locks and settles markets from that. Pausing pauses betting countdowns. Buffering doesn't count as playing. Markets only move forward, so scrubbing backwards can't reopen a locked bet. **Restart round** resets markets and balances, and keeps the players.

## Use a different video

Edit `game.json`: set `youtube_id` (the video must allow embedding) or `video_url` (a direct `.mp4`/`.webm`), optional `captions_url`, the teams, and the markets. Each market has `open_at`, `lock_at` and `reveal_at` in seconds, plus `options` and the index of the correct `answer`. Delete `media/fight.webm`, or set `GAME_FILE=other.json`. A local `media/fight.webm` always overrides `video_url`.

## Hosting

- **ngrok (recommended for a demo):** `./demo.sh`. Free, instant, and it uses your laptop.
- **Render free tier:** push to GitHub, then in Render choose *New → Blueprint* and pick this repo. `render.yaml` is ready. Get the host key from the service's Environment tab and open `https://<app>.onrender.com/?key=<HOST_KEY>`. Free instances sleep after 15 minutes idle (about a minute to wake), and state is in memory, so a restart wipes the game.
- **Vercel won't work as-is:** its serverless functions can't hold WebSocket connections or in-memory game state. You'd need to move the realtime layer to Pusher/Ably plus a KV store.

## Env vars

| Var | Default | |
| --- | --- | --- |
| `PORT` | 8000 | |
| `HOST_KEY` | random | Protects the host screen and controls |
| `PUBLIC_URL` | auto-detected ngrok URL | Base URL for the join link and QR code |
| `GAME_FILE` | `game.json` | |
