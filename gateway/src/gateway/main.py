"""Start the gateway: load and check the rules, then serve."""

import logging
import os
import sys
from pathlib import Path

import uvicorn
from homebrain_contracts import TOKEN_FILE, logs

from . import access
from .app import create_app
from .config import (
    ConfigError,
    Secrets,
    check_secrets,
    load_config,
    private_values,
    warnings,
)

log = logging.getLogger(__name__)


def run() -> None:
    logs.setup()
    rules = Path(os.environ.get("HOMEBRAIN_ACCESS", "/config/access.yaml"))
    secrets = Secrets(Path(os.environ.get("HOMEBRAIN_SECRETS", "/run/secrets")))
    data = Path(os.environ.get("HOMEBRAIN_DATA", "/data"))
    try:
        config = load_config(rules)
        logs.hide(private_values(config))
        check_secrets(config, secrets)
        token = access.load_or_create(Path(os.environ.get("HOMEBRAIN_TOKEN", TOKEN_FILE)))
    except ConfigError as exc:
        print(logs.redact(f"gateway refuses to start: {exc}"), file=sys.stderr)
        raise SystemExit(2) from exc
    logs.hide([token])
    for warning in warnings(config):
        log.warning(warning)
    app = create_app(config, secrets, data, token)
    uvicorn.run(app, host=os.environ.get("HOMEBRAIN_BIND", "0.0.0.0"),  # noqa: S104
                port=int(os.environ.get("HOMEBRAIN_PORT", "8000")), access_log=False,
                log_config=None)  # its own would skip the redaction


if __name__ == "__main__":
    run()
