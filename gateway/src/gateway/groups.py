"""Show the Signal groups the brain's number is in, to find a group_id for access.yaml.

    docker compose exec gateway python -m gateway.groups

With `--join <group_id>` it accepts an invitation first. It prints to the terminal only, never to a
log.
"""

import os
import sys
from pathlib import Path
from urllib.parse import quote

import httpx

from .config import ConfigError, SignalConfig, load_config


def describe(groups: list[dict], signal: SignalConfig) -> str:
    out = []
    for g in groups:
        people = [signal.senders.get(str(m).lower(), str(m)) for m in g.get("members") or []
                  if m != signal.number]
        out.append(f"{g.get('name') or '(no name)'}"
                   + (" (the family group)" if g.get("id") == signal.group_id else "")
                   + ("" if g.get("member", True) else " (invited, not in it yet)")
                   + f"\n  group_id: \"{g.get('id')}\"\n  members: {', '.join(people)}")
    return "\n".join(out) or "The brain's number is in no group yet."


def run() -> None:
    try:
        config = load_config(Path(os.environ.get("HOMEBRAIN_ACCESS", "/config/access.yaml")))
        if not config.signal:
            raise ConfigError("access.yaml has no signal part")
        url = f"{config.signal.url.rstrip('/')}/v1/groups/{quote(config.signal.number)}"
        if len(sys.argv) == 3 and sys.argv[1] == "--join":
            httpx.post(f"{url}/{quote(sys.argv[2], safe='')}/join", timeout=60).raise_for_status()
        resp = httpx.get(url, timeout=60)
        resp.raise_for_status()
    except (ConfigError, httpx.HTTPError) as exc:
        # The text of an HTTP error has the brain's number in it.
        why = (exc if isinstance(exc, ConfigError) else
               f"Signal answered HTTP {exc.response.status_code}"
               if isinstance(exc, httpx.HTTPStatusError) else type(exc).__name__)
        print(f"That did not work: {why}", file=sys.stderr)
        raise SystemExit(1) from exc
    print(describe(resp.json() or [], config.signal))


if __name__ == "__main__":
    run()
