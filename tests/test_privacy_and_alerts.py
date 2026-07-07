"""Privacy guarantees and deterministic alert delivery."""

from __future__ import annotations
import re
import json
import asyncio

import numpy as np
from fastapi.testclient import TestClient

from reachy_nest.media import SimulatedAudioSource
from reachy_nest.events import EventLog, sanitize_text
from reachy_nest.notify import Notifier, ConsoleProvider
from reachy_nest.detection import CryDetector, EnergyCryClassifier


PHONE_RE = re.compile(r"\+\d[\d\s().-]{7,}\d")


def test_sanitizer_redacts_sensitive_text() -> None:
    """URLs, paths, phones, and tokens are removed."""
    dirty = "call +33650924838 or https://x.example/hook at /Users/foo/img.jpg token sk-abcdef1234567890abcdef"
    clean = sanitize_text(dirty)
    assert "+336" not in clean
    assert "https://" not in clean
    assert "/Users/" not in clean
    assert "sk-" not in clean


def test_event_log_retention_and_disable() -> None:
    """Disabling clears; retention prunes."""
    log = EventLog(enabled=True, retention_s=3600)
    log.record("mode_change", mode="idle")
    assert log.events()
    log.configure(enabled=False)
    assert log.events() == []
    log.record("mode_change", mode="idle")
    assert log.events() == []


def test_event_log_never_contains_secrets(client: TestClient, parent_headers: dict[str, str]) -> None:
    """Even after configuring a phone number, the log stays clean."""
    client.post(
        "/feature_settings",
        json={"SIGNAL_USER_PHONE": "+33650924838"},
        headers=parent_headers,
    )
    client.post("/set_mode", json={"mode": "monitoring"}, headers=parent_headers)
    client.post("/control_action", json={"action": "test_alert"}, headers=parent_headers)
    events = client.get("/event_log", headers=parent_headers).json()["events"]
    blob = json.dumps(events)
    assert not PHONE_RE.search(blob)
    assert "650924838" not in blob


def test_feature_settings_hide_secrets(client: TestClient, parent_headers: dict[str, str]) -> None:
    """Settings echo only *_CONFIGURED booleans for secret keys."""
    response = client.post(
        "/feature_settings",
        json={"SIGNAL_USER_PHONE": "+33650924838", "SIGNAL_GATEWAY_API_KEY": "s3cr3t-value-123456"},
        headers=parent_headers,
    )
    blob = json.dumps(response.json())
    assert "+33650924838" not in blob
    assert "s3cr3t-value-123456" not in blob
    settings = response.json()["settings"]
    assert settings["SIGNAL_USER_PHONE_CONFIGURED"] is True
    assert settings["SIGNAL_GATEWAY_API_KEY_CONFIGURED"] is True


def test_test_alert_reports_delivery(client: TestClient, parent_headers: dict[str, str]) -> None:
    """The parent can trigger a test alert and see delivery status."""
    response = client.post("/control_action", json={"action": "test_alert"}, headers=parent_headers)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] in ("sent", "failed")
    state = client.get("/control_state", headers=parent_headers).json()
    assert state["alerts"]["last_alert"]["type"] == "test"


def test_cry_detection_alerts_deterministically() -> None:
    """A confirmed cry triggers provider delivery without any LLM."""

    async def run() -> list[str]:
        source = SimulatedAudioSource()
        provider = ConsoleProvider()
        notifier = Notifier([provider])
        log = EventLog()
        detector = CryDetector(
            source,
            EnergyCryClassifier(),
            notifier,
            log,
            threshold=0.05,
            confirmations=2,
            cooldown_s=0.0,
        )
        detector.start()
        source.inject_cry(seconds=6.0)
        await asyncio.sleep(4.5)
        await detector.stop()
        return provider.sent

    sent = asyncio.run(run())
    assert any("crying" in message for message in sent)


def test_energy_classifier_scores_cry_higher_than_noise() -> None:
    """Sanity check of the fallback classifier."""
    source = SimulatedAudioSource()
    source.start()
    classifier = EnergyCryClassifier()
    noise = source.read_chunk(1.0)
    source.inject_cry()
    cry = source.read_chunk(1.0)
    assert cry is not None and noise is not None
    assert classifier.score(cry) > classifier.score(np.asarray(noise))
