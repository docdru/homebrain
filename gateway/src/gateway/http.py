"""HTTP helpers shared by connectors."""

import base64

import httpx

from .config import AccessConfig, Secrets


def basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()


def authelia_headers(config: AccessConfig, secrets: Secrets, behind: bool) -> dict[str, str]:
    """Credentials for Authelia's HeaderProxyAuthorization strategy, kept out of Authorization."""
    if not behind or not config.authelia:
        return {}
    user, password = secrets.user_and_password(config.authelia.credential)
    return {"Proxy-Authorization": basic(user, password)}


def client(timeout: float | httpx.Timeout = 30, transport: httpx.AsyncBaseTransport | None = None,
           ) -> httpx.AsyncClient:
    # No redirects: a redirect could point the gateway at a host nobody allowed.
    return httpx.AsyncClient(timeout=timeout, follow_redirects=False, transport=transport)
