"""Mode contract checks (mirrors the live verifier's MODE_EXPECTATIONS)."""

from __future__ import annotations

from fastapi.testclient import TestClient


EXPECTATIONS = {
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


def test_mode_contract(client: TestClient, parent_headers: dict[str, str]) -> None:
    """Each mode derives exactly the contracted feature flags."""
    for mode, expected in EXPECTATIONS.items():
        response = client.post("/set_mode", json={"mode": mode}, headers=parent_headers)
        assert response.status_code == 200, f"set_mode {mode} failed"
        state = response.json()
        assert state["mode"] == mode
        assert state["features"] == expected["features"], f"feature mismatch in {mode}"
        assert state["llm_interaction_allowed"] == expected["llm_interaction_allowed"]


def test_unknown_mode_rejected(client: TestClient, parent_headers: dict[str, str]) -> None:
    """Unknown modes 422."""
    assert client.post("/set_mode", json={"mode": "party"}, headers=parent_headers).status_code == 422


def test_idle_cleanup(client: TestClient, parent_headers: dict[str, str]) -> None:
    """Idle disables monitoring, media sessions, and interaction state."""
    client.post("/set_mode", json={"mode": "monitoring"}, headers=parent_headers)
    client.post("/media_session", json={"kind": "video"}, headers=parent_headers)
    state = client.get("/control_state", headers=parent_headers).json()
    assert state["media"]["video_active"] is True
    assert state["features"]["FEATURE_CRY_DETECTION"] is True

    client.post("/set_mode", json={"mode": "idle"}, headers=parent_headers)
    state = client.get("/control_state", headers=parent_headers).json()
    assert state["media"]["video_active"] is False
    assert state["media"]["audio_active"] is False
    assert state["features"]["FEATURE_CRY_DETECTION"] is False
    assert state["interaction"]["active"] is None


def test_media_denied_in_idle(client: TestClient, parent_headers: dict[str, str]) -> None:
    """Media sessions cannot be created while idle."""
    client.post("/set_mode", json={"mode": "idle"}, headers=parent_headers)
    response = client.post("/media_session", json={"kind": "video"}, headers=parent_headers)
    assert response.status_code == 409
