"""The token that shows the gateway it is the brain that calls.

The gateway makes it at its first start, in a volume that only it and the brain mount.
"""

import os
import secrets
from pathlib import Path

from .config import ConfigError


def load_or_create(path: Path) -> str:
    try:
        if not path.exists():
            new = path.with_name(path.name + ".new")
            new.unlink(missing_ok=True)
            with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as fh:
                fh.write(secrets.token_urlsafe(32))
            new.replace(path)
        token = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise ConfigError(
            f"no access to {path}, the token it shares with the brain ({exc.strerror}). Is "
            "compose.yaml older than this version? Then run git pull and docker compose up -d"
        ) from exc
    if len(token) < 32:
        raise ConfigError(f"{path} is damaged; delete it and start again")
    return token
