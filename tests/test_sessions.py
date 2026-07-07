"""Session and route security."""

from __future__ import annotations

from conftest import CONTROL_TOKEN
from fastapi.testclient import TestClient


def test_routes_require_parent_session(client: TestClient) -> None:
    """Every control route must reject unauthenticated requests."""
    protected = [
        ("GET", "/control_state"),
        ("GET", "/app_state"),
        ("GET", "/feature_settings"),
        ("GET", "/event_log"),
        ("POST", "/set_mode"),
        ("POST", "/wake_up"),
        ("POST", "/sleep"),
        ("POST", "/talkback_audio"),
        ("POST", "/media_session"),
    ]
    for method, path in protected:
        response = client.request(method, path, json={} if method == "POST" else None)
        assert response.status_code == 401, f"{method} {path} was not protected"


def test_control_token_unlocks_session(client: TestClient) -> None:
    """POST /session exchanges the control token for a short-lived session."""
    bad = client.post("/session", headers={"Authorization": "Bearer wrong"})
    assert bad.status_code == 401
    good = client.post("/session", headers={"Authorization": f"Bearer {CONTROL_TOKEN}"})
    assert good.status_code == 200
    body = good.json()
    assert body["token"] != CONTROL_TOKEN
    assert body["ttl_seconds"] > 0


def test_session_revocation(client: TestClient, parent_headers: dict[str, str]) -> None:
    """DELETE /session invalidates the token."""
    assert client.get("/control_state", headers=parent_headers).status_code == 200
    client.delete("/session", headers=parent_headers)
    assert client.get("/control_state", headers=parent_headers).status_code == 401


def test_docs_disabled(client: TestClient) -> None:
    """No FastAPI docs on an exposed service."""
    for path in ("/docs", "/redoc", "/openapi.json"):
        assert client.get(path).status_code == 404


def test_no_store_header(client: TestClient) -> None:
    """Responses must not be cacheable."""
    response = client.get("/ready")
    assert response.headers.get("Cache-Control") == "no-store"
