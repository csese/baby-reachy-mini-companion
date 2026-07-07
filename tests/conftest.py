"""Shared fixtures: a fully simulated NestApp behind a TestClient."""

from __future__ import annotations
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ.setdefault("CONTROL_TOKEN", "test-control-token-0123456789abcdef0123")

from reachy_nest.app import NestApp, build_app  # noqa: E402
from reachy_nest.config import Config  # noqa: E402
from reachy_nest.server import create_server  # noqa: E402


CONTROL_TOKEN = os.environ["CONTROL_TOKEN"]


@pytest.fixture()
def nest() -> NestApp:
    """A simulated NestApp."""
    config = Config()
    config.simulated = True
    config.debug_mode = True
    config.control_token = CONTROL_TOKEN
    return build_app(config)


@pytest.fixture()
def client(nest: NestApp) -> TestClient:
    """HTTP client against the parent API."""
    return TestClient(create_server(nest))


@pytest.fixture()
def parent_headers(client: TestClient) -> dict[str, str]:
    """Unlock a parent session and return its auth header."""
    response = client.post("/session", headers={"Authorization": f"Bearer {CONTROL_TOKEN}"})
    assert response.status_code == 200
    return {"Authorization": f"Bearer {response.json()['token']}"}


@pytest.fixture(scope="session")
def live_server() -> str:
    """A real uvicorn server running the simulated app (for streaming tests)."""
    import time
    import socket
    import threading

    import httpx
    import uvicorn

    config = Config()
    config.simulated = True
    config.debug_mode = True
    config.control_token = CONTROL_TOKEN
    app = create_server(build_app(config))

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]

    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx.get(f"{base_url}/ready", timeout=1, trust_env=False)
            break
        except httpx.HTTPError:
            time.sleep(0.1)
    yield base_url
    server.should_exit = True
    thread.join(timeout=5)
