# Reachy Nest — Project Context

## What This Is

**Reachy Nest** is a parent-controlled, local-first monitoring and companion
system for the Reachy Mini robot, rebuilt clean from the PRD in July 2026.
The product contract is `PRD.md` → `docs/PARENT_ROBOT_PRD.md`; the exact HTTP
API is `docs/API_CONTRACT.md`. The previous project (GTC contest conversation
app) is archived untouched in `legacy/` — do not modify it.

## Architecture

Single FastAPI app (`src/reachy_nest/`) serving both the parent API and the
phone PWA (same-origin at `/app`, built assets in `apps/phone-pwa/dist`).

```
Phone PWA ──HTTP(S), bearer session──▶ reachy_nest server ──▶ Reachy Mini daemon HTTP API
                                            │
                                            ├─ camera/mic (on-demand only)
                                            ├─ YAMNet cry detection ─▶ Signal alert (deterministic)
                                            └─ Kokoro TTS / Faster-Whisper / local LLM (Ollama)
```

Modules: `modes.py` (mode contract — the single source of truth for what runs
when), `server.py` (routes), `app.py` (wiring + mode transitions),
`security.py` (parent/media sessions), `events.py` (sanitized event log),
`detection.py` (cry detection), `media.py` (camera/audio sources + simulated
fallbacks), `robot.py` (daemon backend + simulated), `notify.py` (provider
interface, Signal first), `speech.py` (TTS/STT/LLM, all lazy & optional),
`interaction.py` (soothe/story/conversation behaviors).

## Non-Negotiable Design Rules

- **Never gate safety on model behavior**: cry/danger alerts are sent by
  deterministic code (`detection.py` → `notify.py`), never LLM tool calls.
- **The child-facing LLM has no tools** and cannot send notifications, change
  settings, or enable media.
- **Media off by default**: camera/mic start only for an approved media
  session or an enabled detection feature; idle mode tears everything down.
- **No secrets in payloads or logs**: settings echo only `*_CONFIGURED`
  booleans; the event log sanitizes URLs/paths/phones/tokens; no tokens in
  URLs (media uses HTTP-only cookies); FastAPI docs disabled.
- **Feature flags derive from the mode contract** (`MODE_CONTRACT`), ANDed
  with parent globals. Don't invent new flags outside `modes.py`.
- Everything must stay runnable with `--simulated` (no hardware, no heavy
  deps) — tests and the verifier depend on it.

## Development

```bash
uv sync                          # core; --extra ai --extra hardware for full stack
uv run reachy-nest --simulated   # run without hardware
uv run pytest tests/ -q          # 21 tests (uses simulated backends)
uv run ruff format . && uv run ruff check . --fix
uv run mypy --config-file pyproject.toml src/reachy_nest
CONTROL_TOKEN=... uv run python scripts/verify_parent_robot_live.py --base-url http://127.0.0.1:8321
```

The verifier is the acceptance gate: session security, privacy, all six mode
contracts, JPEG/WAV stream evidence, talkback, alert delivery, idle cleanup.

## Known Gotchas (carried over — still true)

- Kokoro TTS spells out onomatopoeia ("Shhh" → "s s s h"); use real words.
- Ollama streams all tool calls under index 0 (only relevant if tools are
  ever reintroduced — see `legacy/.../local/llm.py` for the workaround).
- signal-cli may not be on PATH; `/opt/homebrew/bin` and `/usr/local/bin`
  are checked as fallbacks.
- 3B–4B local models can't reliably chain 3+ sequential tool calls — one
  more reason alerts stay deterministic.
- Stories are a fixed list (Three Little Pigs, Goldilocks) with optional
  narrow-prompt retelling; keep docs accurate about this.

## Git

- Rebuild branch: `rebuild/reachy-nest` (from `codex/parent-dashboard-control-plane`).
- `main` still holds the old contest submission; HF Space syncs from `main` —
  don't push the rebuild to `main` without deciding what happens to the Space.
