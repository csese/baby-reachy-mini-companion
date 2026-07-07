"""Entrypoint: `reachy-nest` starts the parent API server."""

from __future__ import annotations
import logging
import argparse

import uvicorn

from reachy_nest.app import build_app
from reachy_nest.config import Config
from reachy_nest.server import create_server


logger = logging.getLogger(__name__)


def main() -> None:
    """Parse arguments and run the server."""
    parser = argparse.ArgumentParser(description="Reachy Nest — parent-controlled robot monitoring")
    parser.add_argument("--simulated", action="store_true", help="Run without robot/camera/mic hardware")
    parser.add_argument("--host", default=None)
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    config = Config()
    if args.simulated:
        config.simulated = True
    if args.host:
        config.host = args.host
    if args.port:
        config.port = args.port

    nest = build_app(config)
    if config.generated_token:
        # Printed once to the operator console only — never logged to files or
        # exposed via the API. Set CONTROL_TOKEN in .env for a stable token.
        print(f"[reachy-nest] No CONTROL_TOKEN set. Ephemeral token: {config.generated_token}")

    server = create_server(nest)
    uvicorn.run(server, host=config.host, port=config.port, log_level="info")


if __name__ == "__main__":
    main()
