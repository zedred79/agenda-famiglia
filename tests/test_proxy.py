"""Dietro SWAG: l'IP del client si prende da X-Forwarded-For solo se la richiesta arriva dalle reti docker.

Altrimenti da internet si potrebbe fingere un IP di casa (pagina Benvenuto) o, al contrario, tutti
sembrerebbero il container di SWAG, che ha un IP privato e quindi "di casa".
"""

import asyncio
import re
from pathlib import Path

from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.auth import is_local_address

DOCKERFILE = Path(__file__).resolve().parent.parent / "Dockerfile"
SWAG = "172.18.0.5"


def trusted_hosts() -> str:
    return re.search(r"FORWARDED_ALLOW_IPS=(\S+)", DOCKERFILE.read_text()).group(1)


def client_ip(peer: str, forwarded_for: str | None) -> str:
    seen = {}

    async def app(scope, receive, send):
        seen["ip"] = scope["client"][0]

    headers = [(b"x-forwarded-for", forwarded_for.encode())] if forwarded_for else []
    scope = {"type": "http", "scheme": "http", "client": (peer, 1234), "headers": headers}
    asyncio.run(ProxyHeadersMiddleware(app, trusted_hosts=trusted_hosts())(scope, None, None))
    return seen["ip"]


def test_dockerfile_enables_proxy_headers():
    assert "--proxy-headers" in DOCKERFILE.read_text()


def test_internet_client_behind_swag_is_not_local():
    assert not is_local_address(client_ip(SWAG, "8.8.8.8"))


def test_spoofed_home_ip_is_ignored():
    # SWAG aggiunge in fondo l'IP vero: quello che il client ha scritto prima non conta
    assert client_ip(SWAG, "192.168.1.5, 8.8.8.8") == "8.8.8.8"


def test_home_client_behind_swag_is_local():
    assert is_local_address(client_ip(SWAG, "192.168.1.20"))


def test_header_from_untrusted_peer_is_ignored():
    assert client_ip("192.168.1.30", "8.8.8.8") == "192.168.1.30"
