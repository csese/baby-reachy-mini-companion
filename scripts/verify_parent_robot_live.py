"""Live verification for the Reachy Nest parent monitoring flow.

Black-box: point it at the robot app (or a bridge in front of it) and it
verifies the routes the phone PWA depends on. It never prints bearer tokens,
secrets, or raw media.

Usage:
    CONTROL_TOKEN=... python scripts/verify_parent_robot_live.py --base-url http://<host>:8321
"""

from __future__ import annotations
import io
import os
import re
import sys
import json
import math
import time
import wave
import base64
import struct
import argparse
from typing import Any
from dataclasses import field, asdict, dataclass

import httpx


MODE_EXPECTATIONS: dict[str, dict[str, Any]] = {
    "idle": {
        "features": {
            "FEATURE_CRY_DETECTION": False,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": False,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": False,
    },
    "monitoring": {
        "features": {
            "FEATURE_CRY_DETECTION": True,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": True,
            "FEATURE_STORY_TIME": False,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": False,
    },
    "soothing": {
        "features": {
            "FEATURE_CRY_DETECTION": True,
            "FEATURE_AUTO_SOOTHE": True,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": True,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": False,
    },
    "talkback": {
        "features": {
            "FEATURE_CRY_DETECTION": False,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": False,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": False,
    },
    "story": {
        "features": {
            "FEATURE_CRY_DETECTION": False,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": True,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": True,
    },
    "conversation": {
        "features": {
            "FEATURE_CRY_DETECTION": False,
            "FEATURE_AUTO_SOOTHE": False,
            "FEATURE_DANGER_DETECTION": False,
            "FEATURE_STORY_TIME": True,
            "FEATURE_SIGNAL_ALERTS": True,
        },
        "llm_interaction_allowed": True,
    },
}

URL_RE = re.compile(r"https?://[^\s,;]+")
PATH_RE = re.compile(r"(?:/Users|/home|/var|/tmp|/private|/Volumes)/[^\s,;]+")
PHONE_RE = re.compile(r"\+\d[\d\s().-]{7,}\d")
TOKEN_RE = re.compile(r"\b(?:sk-[A-Za-z0-9._-]+|[A-Za-z0-9_-]{24,}\.[A-Za-z0-9._-]+|[A-Za-z0-9_-]{32,})\b")


def sanitize(detail: str) -> str:
    """Redact anything sensitive before recording a check detail."""
    text = URL_RE.sub("[redacted-url]", detail)
    text = PATH_RE.sub("[redacted-path]", text)
    text = PHONE_RE.sub("[redacted-phone]", text)
    return TOKEN_RE.sub("[redacted-token]", text)


@dataclass
class Check:
    """One verification result."""

    name: str
    passed: bool
    detail: str = ""


@dataclass
class Report:
    """Full verifier report."""

    base_url_redacted: str = "[redacted-url]"
    started_at: float = field(default_factory=time.time)
    checks: list[Check] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        """All checks passed."""
        return all(check.passed for check in self.checks)


def make_wav_clip(seconds: float = 1.0, rate: int = 16000) -> str:
    """Generate a base64 WAV test clip."""
    n = int(rate * seconds)
    frames = b"".join(struct.pack("<h", int(0.3 * 32767 * math.sin(2 * math.pi * 440 * i / rate))) for i in range(n))
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(rate)
        wav_file.writeframes(frames)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


class Verifier:
    """Runs the acceptance checks against a live deployment."""

    def __init__(self, base_url: str, control_token: str, timeout_s: float = 15.0) -> None:
        """Configure the HTTP client."""
        self.client = httpx.Client(base_url=base_url.rstrip("/"), timeout=timeout_s)
        self.control_token = control_token
        self.headers: dict[str, str] = {}
        self.report = Report()

    def check(self, name: str, passed: bool, detail: str = "") -> None:
        """Record a check."""
        self.report.checks.append(Check(name=name, passed=passed, detail=sanitize(detail)))
        marker = "PASS" if passed else "FAIL"
        print(f"[{marker}] {name}" + (f" — {sanitize(detail)}" if detail else ""))

    # --- checks ---

    def verify_session_security(self) -> None:
        """Routes locked without auth; control token mints a session."""
        response = self.client.get("/control_state")
        self.check("route_locked_without_session", response.status_code == 401)
        response = self.client.post("/session", headers={"Authorization": "Bearer wrong-token"})
        self.check("session_rejects_bad_token", response.status_code == 401)
        response = self.client.post("/session", headers={"Authorization": f"Bearer {self.control_token}"})
        ok = response.status_code == 200 and "token" in response.json()
        self.check("session_unlock", ok)
        if ok:
            self.headers = {"Authorization": f"Bearer {response.json()['token']}"}
        for path in ("/docs", "/redoc", "/openapi.json"):
            self.check(f"docs_disabled{path.replace('/', '_')}", self.client.get(path).status_code == 404)

    def verify_privacy(self) -> None:
        """Event log exists and payloads carry no secrets."""
        response = self.client.get("/event_log", headers=self.headers)
        self.check("event_log_available", response.status_code == 200)
        blob = json.dumps(response.json())
        clean = not PHONE_RE.search(blob) and "Bearer" not in blob
        self.check("event_log_no_sensitive_data", clean)
        state = self.client.get("/control_state", headers=self.headers).json()
        self.check("control_state_no_secrets", not TOKEN_RE.search(json.dumps(state.get("alerts", {}))))

    def verify_modes(self) -> None:
        """Every mode matches the contract."""
        for mode, expected in MODE_EXPECTATIONS.items():
            response = self.client.post("/set_mode", json={"mode": mode}, headers=self.headers)
            if response.status_code != 200:
                self.check(f"mode_{mode}", False, f"set_mode returned {response.status_code}")
                continue
            state = response.json()
            features_ok = state.get("features") == expected["features"]
            llm_ok = state.get("llm_interaction_allowed") == expected["llm_interaction_allowed"]
            self.check(f"mode_{mode}", features_ok and llm_ok)

    def verify_video(self) -> None:
        """Video stream serves real JPEG frames."""
        self.client.post("/set_mode", json={"mode": "monitoring"}, headers=self.headers)
        session = self.client.post("/media_session", json={"kind": "video"}, headers=self.headers)
        if session.status_code != 200:
            self.check("video_media_session", False, f"status {session.status_code}")
            return
        self.check("video_media_session", True)
        collected = b""
        try:
            with self.client.stream("GET", session.json().get("stream_path", "/video_feed")) as response:
                for chunk in response.iter_bytes():
                    collected += chunk
                    if len(collected) > 8192:
                        break
        except httpx.HTTPError as error:
            self.check("video_stream_frames", False, str(error))
            return
        self.check("video_stream_frames", b"\xff\xd8" in collected, f"{len(collected)} bytes")

    def verify_audio(self) -> None:
        """Audio stream serves WAV data."""
        session = self.client.post("/media_session", json={"kind": "audio"}, headers=self.headers)
        if session.status_code != 200:
            self.check("audio_media_session", False, f"status {session.status_code}")
            return
        self.check("audio_media_session", True)
        collected = b""
        try:
            with self.client.stream("GET", session.json().get("stream_path", "/audio_stream")) as response:
                for chunk in response.iter_bytes():
                    collected += chunk
                    if len(collected) > 4096:
                        break
        except httpx.HTTPError as error:
            self.check("audio_stream_data", False, str(error))
            return
        self.check("audio_stream_data", collected.startswith(b"RIFF"), f"{len(collected)} bytes")

    def verify_talkback(self) -> None:
        """Talkback accepts a clip (physical playback confirmed by the operator)."""
        self.client.post("/set_mode", json={"mode": "talkback"}, headers=self.headers)
        response = self.client.post("/talkback_audio", json={"audio_base64": make_wav_clip(1.0)}, headers=self.headers)
        self.check("talkback_accepted", response.status_code == 200)

    def verify_notifications(self, require_recent_cry: bool) -> None:
        """Test alert delivery, and optionally a recent real baby_crying alert."""
        response = self.client.post("/control_action", json={"action": "test_alert"}, headers=self.headers)
        ok = response.status_code == 200 and response.json().get("status") == "sent"
        self.check("test_alert_delivered", ok, f"status={response.json().get('status', '?')}")
        if require_recent_cry:
            events = self.client.get("/event_log", headers=self.headers).json().get("events", [])
            recent = [
                event
                for event in events
                if event.get("type") == "baby_crying" and time.time() - float(event.get("at", 0)) < 24 * 3600
            ]
            self.check("recent_baby_crying_alert", bool(recent))

    def verify_idle_cleanup(self) -> None:
        """Idle disables monitoring, media, and interaction."""
        self.client.post("/set_mode", json={"mode": "idle"}, headers=self.headers)
        state = self.client.get("/control_state", headers=self.headers).json()
        media = state.get("media", {})
        cleaned = (
            not media.get("video_active")
            and not media.get("audio_active")
            and not state.get("features", {}).get("FEATURE_CRY_DETECTION")
            and state.get("interaction", {}).get("active") in (None, "")
        )
        self.check("idle_cleanup", cleaned)

    def run(self, require_recent_cry: bool = False) -> Report:
        """Run all checks in order."""
        self.verify_session_security()
        if not self.headers:
            return self.report
        self.verify_privacy()
        self.verify_modes()
        self.verify_video()
        self.verify_audio()
        self.verify_talkback()
        self.verify_notifications(require_recent_cry)
        self.verify_idle_cleanup()
        # Lock the session behind us.
        self.client.delete("/session", headers=self.headers)
        return self.report


def main() -> int:
    """CLI."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True)
    parser.add_argument("--require-recent-cry", action="store_true")
    parser.add_argument("--report-path", default="reports/parent-robot-verification.json")
    args = parser.parse_args()

    control_token = os.getenv("CONTROL_TOKEN", "")
    if not control_token:
        print("Set CONTROL_TOKEN in the environment.", file=sys.stderr)
        return 2

    verifier = Verifier(args.base_url, control_token)
    report = verifier.run(require_recent_cry=args.require_recent_cry)

    os.makedirs(os.path.dirname(args.report_path) or ".", exist_ok=True)
    with open(args.report_path, "w") as handle:
        json.dump(asdict(report), handle, indent=2)
    print(f"\n{'ALL CHECKS PASSED' if report.ok else 'CHECKS FAILED'} — report written")
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
