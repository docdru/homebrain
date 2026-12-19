"""Start the gateway: load and check the rules, then serve."""

import logging
import os
import sys
from pathlib import Path

import uvicorn

from .app import create_app
from .config import ConfigError, Secrets, check_secrets, load_config


def run() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    access = Path(os.environ.get("HOMEBRAIN_ACCESS", "/config/access.yaml"))
    secrets = Secrets(Path(os.environ.get("HOMEBRAIN_SECRETS", "/run/secrets")))
    data = Path(os.environ.get("HOMEBRAIN_DATA", "/data"))
    try:
        config = load_config(access)
        check_secrets(config, secrets)
    except ConfigError as exc:
        print(f"gateway refuses to start: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc
    app = create_app(config, secrets, data)
    uvicorn.run(app, host=os.environ.get("HOMEBRAIN_BIND", "0.0.0.0"),  # noqa: S104
                port=int(os.environ.get("HOMEBRAIN_PORT", "8000")), access_log=False)


if __name__ == "__main__":
    run()
