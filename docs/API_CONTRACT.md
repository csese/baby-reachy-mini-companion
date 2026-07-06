# Reachy Nest Parent API Contract

Recovered from the phone PWA build, bridge bytecode, and live verifier. This is
the black-box contract the robot app (and any bridge in front of it) must satisfy.
The PWA points at a single base URL — either the LAN robot app directly or a
remote bridge that proxies to it.

## Auth model

- `POST /session` with `Authorization: Bearer <CONTROL_TOKEN>` →
  `{"token", "expires_at", "ttl_seconds"}`. The control token is never stored by
  the PWA; the short-lived parent session token is used for all other routes.
- `DELETE /session` with the parent session token revokes it and all media sessions.
- All other routes require `Authorization: Bearer <parent_session_token>`.
- Media streams authenticate with an HTTP-only cookie (`reachy_media_<kind>`) set
  by `POST /media_session`, scoped to a parent session, TTL ~300s.
- Security invariants: no FastAPI docs routes, explicit CORS, rate limiting,
  `Cache-Control: no-store`, no tokens in URLs, no secrets/phones/paths in
  responses or logs (verifier scans for URLs, tokens, phone numbers, filesystem
  paths in every payload).

## Routes used by the PWA

| Route | Method | Body / Response |
| --- | --- | --- |
| `/ready` | GET | Robot/bridge reachability. |
| `/session` | POST / DELETE | Unlock / lock parent session (see above). |
| `/app_state` | GET | `{"state": ...}` robot app lifecycle state. |
| `/start_app` | POST | Body: feature settings dict. Starts the robot app. |
| `/control_state` | GET | `{"mode", feature flags, alert status, ...}` — the dashboard state blob. Also returned by most POSTs. |
| `/set_mode` | POST | `{"mode": "idle"\|"monitoring"\|"soothing"\|"talkback"\|"story"\|"conversation"}` |
| `/control_action` | POST | `{"action": "pause"\|"story"\|"test_alert"\|...}`; `test_alert` → `{"status": "sent", "provider": ...}` |
| `/wake_up`, `/sleep`, `/hold_still`, `/total_shutdown` | POST | Robot lifecycle; `total_shutdown` is the destructive confirm-gated action. |
| `/head_move` | POST | `{"direction": ...}` |
| `/feature_settings` | GET / POST | Keys incl. `FEATURE_*` toggles and notifier config: `SIGNAL_USER_PHONE`, `SIGNAL_GATEWAY_URL`, `SIGNAL_GATEWAY_API_KEY`, `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, `WHATSAPP_GATEWAY_URL`, `WHATSAPP_GATEWAY_API_KEY`, `WHATSAPP_TO_PHONE`. Response echoes `{"settings": ...}` with secrets replaced by `*_CONFIGURED` booleans. |
| `/privacy_settings` | POST | `{"event_log_enabled": bool, "event_retention_seconds": int}` |
| `/event_log` | GET | `{"events": [...]}`; entries are key/value metadata, privacy-sanitized. |
| `/event_log/clear` | POST | Clears the log. |
| `/media_session` | POST | `{"kind": "video"\|"audio"}` → `{"stream_path": ...}` + sets media cookie. |
| `/video_feed` | GET | `multipart/x-mixed-replace; boundary=frame` MJPEG, cookie-gated. |
| `/audio_stream` | GET | Chunked `audio/wav`, cookie-gated. |
| `/talkback_audio` | POST | `{"audio_base64": <wav>}`; PWA enforces 0.25–20 s clips. |
| `/set_language` | POST | `{"language": "en"\|"fr"\|"es"}`; `/language_state` GET. |

## Mode contract (verifier `MODE_EXPECTATIONS`)

| Mode | CRY | AUTO_SOOTHE | DANGER | STORY_TIME | SIGNAL_ALERTS | LLM allowed |
| --- | --- | --- | --- | --- | --- | --- |
| idle | off | off | off | off | on | no |
| monitoring | on | off | on | off | on | no |
| soothing | on | on | off | on | on | no |
| talkback | off | off | off | off | on | no |
| story | off | off | off | on | on | yes |
| conversation | off | off | off | on | on | yes |

Idle must also tear down monitoring, media sessions, and interaction state.

## Verifier acceptance (scripts/verify_parent_robot_live.py)

Black-box, points at bridge or robot URL, never prints tokens/raw media.
Checks: session security, privacy settings + event log, per-mode contracts,
video stream evidence (real JPEG frames), audio stream evidence (WAV data),
talkback acceptance, test notification delivery, recent real `baby_crying`
alert, idle cleanup. Sanitizes URLs, paths, phone numbers, token-like strings
from all recorded details.
