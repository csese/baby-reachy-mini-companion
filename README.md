# Reachy Nest

A parent-controlled, local-first monitoring and companion system for
[Reachy Mini](https://www.pollen-robotics.com/reachy-mini/). Watch and listen
to the nursery on demand, get a deterministic alert when your baby cries, talk
back through the robot, and enable story or Q&A modes — all processed on your
own machines, with nothing stored by default.

Built by a dad for his actual baby. The previous iteration of this project
(the GTC contest conversation app) lives untouched in [`legacy/`](legacy/).

## What the parent can do

Open the phone app and see whether the robot is online and what mode it is in;
start/stop live video (MJPEG) and audio explicitly; receive a Signal alert when
local cry detection confirms crying; hold a button to speak through the robot;
enable soothe, story, or conversation modes; and switch everything off into a
passive idle mode. Every behavior is gated by the parent-selected mode:

| Mode | Cry detection | Media on demand | Robot speaks | LLM |
| --- | --- | --- | --- | --- |
| Idle | off | no | no | no |
| Monitoring | **on** | yes | no | no |
| Soothing | **on** | yes | scripted phrases | no |
| Talkback | off | optional | parent's voice | no |
| Story | off | optional | fixed story list | narrow prompt |
| Conversation | off | optional | child-safe Q&A | child-safe prompt |

Full product contract: [PRD.md](PRD.md) → [docs/PARENT_ROBOT_PRD.md](docs/PARENT_ROBOT_PRD.md),
API in [docs/API_CONTRACT.md](docs/API_CONTRACT.md).

## Design rules

Local-first: camera frames, microphone audio, and model inputs stay on the
home network. No default storage of video, audio, transcripts, or child
events; the event log keeps only sanitized type/timestamp metadata with a
bounded retention window. Alert delivery is deterministic code — never an LLM
tool call. The child-interaction LLM has no tools: it cannot send messages,
change settings, or start media. Sessions are short-lived; the control token
never leaves the unlock request; media streams are gated by HTTP-only cookies
so no token ever appears in a URL.

## Quick start (Mac + robot on LAN)

```bash
uv sync                                  # core server
uv sync --extra ai --extra hardware      # + cry detection, TTS/STT, camera/mic

cp .env.example .env                     # set CONTROL_TOKEN (32+ chars)
uv run reachy-nest                       # starts on :8321
```

Then on your phone (same Wi-Fi): open `http://<mac-ip>:8321/` — the parent PWA
is served same-origin at `/app/`. Enter `http://<mac-ip>:8321` as the bridge
URL and unlock with your `CONTROL_TOKEN`.

No hardware handy? `uv run reachy-nest --simulated` runs the entire product
with a simulated robot, camera, and microphone.

The robot itself is driven through the Reachy Mini daemon's HTTP API
(`ROBOT_CONTROL_BASE_URL`, default `http://127.0.0.1:8000`) — run the official
daemon on the machine connected to the robot.

## Verify a live deployment

The acceptance gate is the black-box verifier (session security, privacy,
all six mode contracts, real video/audio stream evidence, talkback, alert
delivery, idle cleanup):

```bash
CONTROL_TOKEN=... uv run python scripts/verify_parent_robot_live.py \
    --base-url http://<host>:8321
```

Add `--require-recent-cry` once a real cry alert has fired within 24 h.

## Development

```bash
uv run pytest tests/ -v      # 21 tests incl. live-server streaming tests
uv run ruff format . && uv run ruff check . --fix
uv run mypy --config-file pyproject.toml src/reachy_nest
```

Layout: `src/reachy_nest/` — `modes.py` (the contract), `server.py` (parent
API), `app.py` (wiring), `security.py`, `events.py`, `detection.py` (YAMNet
cry detection), `media.py`, `robot.py`, `notify.py`, `speech.py`,
`interaction.py`. Remote access (Tailscale bridge) and the PWA source rebuild
are tracked as follow-ups; the built PWA in `apps/phone-pwa/dist` is served by
the app.
