"""Parent API server.

Implements the black-box contract in docs/API_CONTRACT.md: session unlock,
mode switching, on-demand media, talkback, notifications, and the privacy
event log. Security posture: no docs routes, explicit CORS, rate limiting,
no-store responses, cookie-gated media, and nothing sensitive in any payload.
"""

from __future__ import annotations
import time
import asyncio
import logging
from typing import Any
from pathlib import Path

from fastapi import Header, FastAPI, Request, Response, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.middleware.cors import CORSMiddleware

from reachy_nest.app import NestApp
from reachy_nest.media import wav_header, mjpeg_stream, float_to_pcm16, decode_wav_base64
from reachy_nest.modes import Mode
from reachy_nest.security import bearer_token, media_cookie_name


logger = logging.getLogger(__name__)

LANGUAGES = {"en": "English", "fr": "French", "es": "Spanish"}

MIN_TALKBACK_SECONDS = 0.25
MAX_TALKBACK_SECONDS = 20.0


def create_server(nest: NestApp) -> FastAPI:
    """Build the FastAPI app around a wired NestApp."""
    api = FastAPI(title="Reachy Nest", docs_url=None, redoc_url=None, openapi_url=None)

    if nest.config.cors_origins:
        api.add_middleware(
            CORSMiddleware,
            allow_origins=nest.config.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type"],
        )

    request_times: dict[str, list[float]] = {}

    @api.middleware("http")
    async def security_middleware(request: Request, call_next):  # noqa: ANN001, ANN202
        client_host = request.client.host if request.client else "unknown"
        now = time.monotonic()
        recent = [t for t in request_times.get(client_host, []) if t >= now - 60]
        if len(recent) >= nest.config.rate_limit_per_minute:
            return JSONResponse({"detail": "Rate limit exceeded"}, status_code=429)
        recent.append(now)
        request_times[client_host] = recent
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        return response

    # --- auth helpers ---

    def require_parent(authorization: str | None) -> str | None:
        token = bearer_token(authorization)
        if not nest.sessions.check_parent_session(token):
            raise HTTPException(status_code=401, detail="Parent session required")
        return token

    def cookie_secure(request: Request) -> bool:
        override = nest.config.media_cookie_secure
        if override in {"1", "true", "yes"}:
            return True
        if override in {"0", "false", "no"}:
            return False
        proto = request.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
        return request.url.scheme == "https" or proto == "https"

    # --- session ---

    @api.post("/session")
    async def create_session(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        token = bearer_token(authorization)
        if not nest.sessions.check_control_token(token):
            raise HTTPException(status_code=401, detail="Invalid control token")
        nest.event_log.record("parent_unlock")
        return nest.sessions.create_parent_session()

    @api.delete("/session")
    async def delete_session(response: Response, authorization: str | None = Header(default=None)) -> dict[str, Any]:
        token = bearer_token(authorization)
        nest.sessions.revoke_parent_session(token)
        for kind in ("video", "audio"):
            response.delete_cookie(media_cookie_name(kind), path="/")
        nest.event_log.record("parent_lock")
        return {"ok": True}

    # --- status ---

    @api.get("/ready")
    async def ready() -> dict[str, Any]:
        return {"ok": True, "robot_reachable": await nest.robot.is_reachable()}

    @api.get("/app_state")
    async def app_state(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        return {"state": nest.robot.state}

    @api.get("/control_state")
    async def control_state(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        return nest.control_state()

    # --- lifecycle ---

    @api.post("/start_app")
    async def start_app(
        payload: dict[str, Any] | None = None, authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_parent(authorization)
        if payload:
            nest.settings.update(payload)
        await nest.robot.start_app()
        nest.event_log.record("app_start")
        return nest.control_state()

    @api.post("/wake_up")
    async def wake_up(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        try:
            await nest.robot.wake_up()
        except Exception:
            logger.exception("Wake failed")
            raise HTTPException(status_code=502, detail="Robot did not respond") from None
        nest.event_log.record("wake_up")
        return nest.control_state()

    @api.post("/sleep")
    async def sleep(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        await nest.enter_mode(Mode.IDLE)
        try:
            await nest.robot.sleep()
        except Exception:
            logger.exception("Sleep failed")
            raise HTTPException(status_code=502, detail="Robot did not respond") from None
        nest.event_log.record("sleep")
        return nest.control_state()

    @api.post("/hold_still")
    async def hold_still(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        await nest.interaction.stop()
        try:
            await nest.robot.hold_still()
        except Exception:
            logger.exception("Hold still failed")
        nest.event_log.record("hold_still")
        return nest.control_state()

    @api.post("/head_move")
    async def head_move(payload: dict[str, Any], authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        direction = str(payload.get("direction", "")).lower()
        try:
            await nest.robot.head_move(direction)
        except ValueError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
        except Exception:
            logger.exception("Head move failed")
            raise HTTPException(status_code=502, detail="Robot did not respond") from None
        nest.event_log.record("head_move", direction=direction)
        return {"ok": True}

    @api.post("/total_shutdown")
    async def total_shutdown(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        await nest.enter_mode(Mode.IDLE)
        await nest.robot.shutdown()
        nest.event_log.record("total_shutdown")
        return nest.control_state()

    # --- modes & actions ---

    @api.post("/set_mode")
    async def set_mode(payload: dict[str, Any], authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        raw = str(payload.get("mode", "")).lower()
        try:
            mode = Mode(raw)
        except ValueError:
            raise HTTPException(status_code=422, detail="Unknown mode") from None
        await nest.enter_mode(mode)
        return nest.control_state()

    @api.post("/control_action")
    async def control_action(
        payload: dict[str, Any], authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_parent(authorization)
        action = str(payload.get("action", "")).lower()
        if action == "pause":
            nest.interaction.paused = True
            nest.event_log.record("control_action", action="pause")
            return nest.control_state()
        if action == "resume":
            nest.interaction.paused = False
            nest.event_log.record("control_action", action="resume")
            return nest.control_state()
        if action == "story":
            if not nest.modes.llm_interaction_allowed() and nest.modes.mode is not Mode.SOOTHING:
                raise HTTPException(status_code=409, detail="Story not allowed in this mode")
            await nest.interaction.start_story(payload.get("title"))
            nest.event_log.record("control_action", action="story")
            return nest.control_state()
        if action == "test_alert":
            status = await nest.notifier.send_alert("test", "Reachy Nest test alert.")
            nest.event_log.record("test_alert", status=status["status"], provider=status.get("provider"))
            return {**status, **nest.control_state()}
        if action == "simulate_cry":
            if not nest.config.debug_mode or not hasattr(nest.audio_source, "inject_cry"):
                raise HTTPException(status_code=404, detail="Not available")
            nest.audio_source.inject_cry()
            return {"ok": True}
        raise HTTPException(status_code=422, detail="Unknown action")

    # --- settings ---

    @api.get("/feature_settings")
    async def get_feature_settings(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        return {"settings": nest.settings.sanitized(), **nest.control_state()}

    @api.post("/feature_settings")
    async def post_feature_settings(
        payload: dict[str, Any], authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_parent(authorization)
        nest.settings.update(payload)
        await nest.apply_mode_services()
        nest.event_log.record("feature_settings_change")
        return {"settings": nest.settings.sanitized(), **nest.control_state()}

    @api.post("/privacy_settings")
    async def privacy_settings(
        payload: dict[str, Any], authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_parent(authorization)
        enabled = payload.get("event_log_enabled")
        retention = payload.get("event_retention_seconds")
        nest.event_log.configure(
            enabled=bool(enabled) if enabled is not None else None,
            retention_s=int(retention) if retention is not None else None,
        )
        return nest.control_state()

    # --- event log ---

    @api.get("/event_log")
    async def event_log(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        return {"events": nest.event_log.events()}

    @api.post("/event_log/clear")
    async def event_log_clear(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        nest.event_log.clear()
        return nest.control_state()

    # --- language ---

    @api.get("/language_state")
    async def language_state(authorization: str | None = Header(default=None)) -> dict[str, Any]:
        require_parent(authorization)
        lang = nest.interaction.language
        return {"language": lang, "label": LANGUAGES.get(lang, lang), "available": LANGUAGES}

    @api.post("/set_language")
    async def set_language(
        payload: dict[str, Any], authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_parent(authorization)
        lang = str(payload.get("language", "")).lower()
        if lang not in LANGUAGES:
            raise HTTPException(status_code=422, detail="Unsupported language")
        nest.interaction.language = lang
        nest.event_log.record("language_change", language=lang)
        return {"language": lang, "label": LANGUAGES[lang], "applied": True}

    # --- media ---

    @api.post("/media_session")
    async def media_session(
        payload: dict[str, Any],
        request: Request,
        response: Response,
        authorization: str | None = Header(default=None),
    ) -> dict[str, Any]:
        parent = require_parent(authorization)
        kind = str(payload.get("kind", "")).lower()
        if kind not in ("video", "audio"):
            raise HTTPException(status_code=422, detail="Unknown media kind")
        if nest.modes.mode is Mode.IDLE:
            raise HTTPException(status_code=409, detail="Media unavailable in idle mode")
        session = nest.sessions.create_media_session(kind, parent)
        response.set_cookie(
            media_cookie_name(kind),
            session["token"],
            max_age=session["ttl_seconds"],
            httponly=True,
            secure=cookie_secure(request),
            samesite="none" if cookie_secure(request) else "lax",
            path="/",
        )
        nest.start_media(kind)
        nest.event_log.record("media_session", kind=kind)
        return {
            "kind": kind,
            "expires_at": session["expires_at"],
            "ttl_seconds": session["ttl_seconds"],
            "stream_path": "/video_feed" if kind == "video" else "/audio_stream",
        }

    @api.get("/video_feed")
    async def video_feed(request: Request) -> StreamingResponse:
        cookie = request.cookies.get(media_cookie_name("video"))
        if not nest.sessions.check_media_session(cookie, "video"):
            raise HTTPException(status_code=401, detail="Invalid media session")

        def active() -> bool:
            return nest.sessions.check_media_session(cookie, "video") and nest.modes.mode is not Mode.IDLE

        return StreamingResponse(
            mjpeg_stream(nest.camera, active), media_type="multipart/x-mixed-replace; boundary=frame"
        )

    @api.get("/audio_stream")
    async def audio_stream(request: Request) -> StreamingResponse:
        cookie = request.cookies.get(media_cookie_name("audio"))
        if not nest.sessions.check_media_session(cookie, "audio"):
            raise HTTPException(status_code=401, detail="Invalid media session")

        async def chunks():  # noqa: ANN202
            yield wav_header()
            while nest.sessions.check_media_session(cookie, "audio") and nest.modes.mode is not Mode.IDLE:
                data = nest.audio_source.read_chunk(seconds=0.25)
                if data is not None and data.size and not nest.player.speaking:
                    yield float_to_pcm16(data)
                await asyncio.sleep(0.25)

        return StreamingResponse(chunks(), media_type="audio/wav")

    # --- talkback ---

    @api.post("/talkback_audio")
    async def talkback_audio(
        payload: dict[str, Any], authorization: str | None = Header(default=None)
    ) -> dict[str, Any]:
        require_parent(authorization)
        encoded = payload.get("audio_base64")
        if not isinstance(encoded, str) or not encoded:
            raise HTTPException(status_code=422, detail="audio_base64 required")
        try:
            samples, rate = decode_wav_base64(encoded, max_seconds=MAX_TALKBACK_SECONDS)
        except Exception:
            raise HTTPException(status_code=422, detail="Invalid audio clip") from None
        duration = len(samples) / max(rate, 1)
        if duration < MIN_TALKBACK_SECONDS:
            raise HTTPException(status_code=422, detail="Clip too short")
        # Listener suppression happens inside the player (speaking flag).
        await nest.player.play_samples(samples, rate)
        nest.event_log.record("talkback", duration_s=duration)
        return {"ok": True, "duration_s": round(duration, 2)}

    # --- phone PWA (served same-origin so no CORS setup is needed on LAN) ---

    pwa_dist = Path(__file__).resolve().parents[2] / "apps" / "phone-pwa" / "dist"
    if pwa_dist.is_dir():
        from fastapi.staticfiles import StaticFiles

        api.mount("/app", StaticFiles(directory=str(pwa_dist), html=True), name="pwa")

        @api.get("/")
        async def root() -> Response:
            return Response(status_code=307, headers={"Location": "/app/"})

        _root = root

    # Silence unused-variable warnings for route functions.
    _ = (
        create_session,
        delete_session,
        ready,
        app_state,
        control_state,
        start_app,
        wake_up,
        sleep,
        hold_still,
        head_move,
        total_shutdown,
        set_mode,
        control_action,
        get_feature_settings,
        post_feature_settings,
        privacy_settings,
        event_log,
        event_log_clear,
        language_state,
        set_language,
        media_session,
        video_feed,
        audio_stream,
        talkback_audio,
        security_middleware,
    )
    return api
