import base64
import hashlib
import hmac
import ipaddress
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send


def _ip_address(value: str):
    if "%" in value:
        return None
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def _authority(value: str, scheme: str) -> tuple[str, int] | None:
    if not re.fullmatch(r"(?:[A-Za-z0-9.-]+|\[[0-9a-fA-F:.]+\])(?::[0-9]{1,5})?", value):
        return None
    try:
        parsed = urlsplit(f"{scheme}://{value}")
        hostname, port = parsed.hostname, parsed.port
    except ValueError:
        return None
    if not hostname or port == 0:
        return None
    if ":" in hostname and _ip_address(hostname) is None:
        return None
    return hostname, port or (443 if scheme == "https" else 80)


def _origin(value: str) -> tuple[str, tuple[str, int]] | None:
    scheme, separator, host = value.partition("://")
    if separator and scheme in {"http", "https"}:
        authority = _authority(host, scheme)
        if authority:
            return scheme, authority
    return None


def _local_host(hostname: str) -> bool:
    address = _ip_address(hostname)
    return hostname == "localhost" or bool(address and address.is_loopback)


@dataclass(frozen=True)
class SharedAccess:
    authority: tuple[str, int]
    credential_digest: bytes = field(repr=False)
    trusted_proxies: frozenset[ipaddress.IPv4Address | ipaddress.IPv6Address]


def load_shared_access() -> SharedAccess | None:
    mode = os.getenv("PACS_SHARED_MODE", "false").strip().lower()
    if mode in {"false", "no", "0"}:
        return None
    if mode not in {"true", "yes", "1"}:
        raise ValueError("PACS_SHARED_MODE must be true or false.")

    origin = _origin(os.getenv("PACS_SHARED_ORIGIN", ""))
    if origin is None or origin[0] != "https":
        raise ValueError("PACS_SHARED_ORIGIN must be an HTTPS origin without a path.")

    username = os.getenv("PACS_SHARED_USER", "")
    if not re.fullmatch(r"[A-Za-z0-9_.@-]{1,64}", username):
        raise ValueError("PACS_SHARED_USER must be a valid operator name.")

    password = os.getenv("PACS_SHARED_PASSWORD", "")
    password_file = os.getenv("PACS_SHARED_PASSWORD_FILE", "")
    if password_file:
        if password:
            raise ValueError("Set either PACS_SHARED_PASSWORD or PACS_SHARED_PASSWORD_FILE.")
        try:
            password = Path(password_file).read_text(encoding="utf-8").rstrip("\r\n")
        except (OSError, UnicodeError):
            raise ValueError("PACS_SHARED_PASSWORD_FILE could not be read.") from None
    if not re.fullmatch(r"[!-~]{20,256}", password):
        raise ValueError("PACS_SHARED_PASSWORD must contain 20 to 256 printable ASCII characters without spaces.")

    trusted_proxies = set()
    for value in os.getenv("PACS_TRUSTED_PROXY_IPS", "").split(","):
        address = _ip_address(value.strip())
        if not address or address.is_unspecified or address.is_multicast:
            raise ValueError("PACS_TRUSTED_PROXY_IPS must contain one or more explicit proxy IP addresses.")
        trusted_proxies.add(address)
    digest = hashlib.sha256(f"{username}:{password}".encode("ascii")).digest()
    return SharedAccess(origin[1], digest, frozenset(trusted_proxies))


def _authenticated(headers: Headers, credential_digest: bytes) -> bool:
    values = headers.getlist("authorization")
    if len(values) != 1:
        return False
    scheme, _, credentials = values[0].partition(" ")
    if scheme.lower() != "basic" or len(credentials) > 512:
        return False
    try:
        decoded = base64.b64decode(credentials, validate=True)
    except ValueError:
        return False
    return hmac.compare_digest(hashlib.sha256(decoded).digest(), credential_digest)


class DeploymentAccessMiddleware:
    def __init__(self, app: ASGIApp, shared: SharedAccess | None):
        self.app = app
        self.shared = shared

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_private(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["Cache-Control"] = "no-store"
                headers["Cross-Origin-Resource-Policy"] = "same-origin"
                headers["Referrer-Policy"] = "same-origin"
            await send(message)

        headers = Headers(scope=scope)
        scheme = "https" if self.shared else scope["scheme"]
        host_values = headers.getlist("host")
        host = _authority(host_values[0], scheme) if len(host_values) == 1 else None
        client = scope.get("client")
        peer = _ip_address(client[0]) if client else None
        origins = headers.getlist("origin")
        fetch_sites = headers.getlist("sec-fetch-site")

        # Keep a minimal process probe for Compose. It exposes no service metadata.
        if (scope["method"] == "GET" and scope["path"] == "/health/live"
                and host and _local_host(host[0]) and peer and peer.is_loopback and not origins):
            await Response(status_code=204)(scope, receive, send_private)
            return

        if not host or (host != self.shared.authority if self.shared else not _local_host(host[0])):
            response = JSONResponse({"detail": "Invalid request host."}, status_code=400)
        elif self.shared and (
            peer not in self.shared.trusted_proxies or headers.getlist("x-forwarded-proto") != ["https"]
        ):
            response = JSONResponse({"detail": "A trusted HTTPS proxy is required."}, status_code=403)
        elif (
            (origins and (len(origins) != 1 or _origin(origins[0]) != (scheme, host)))
            or (
                scope["method"] not in {"GET", "HEAD", "OPTIONS"}
                and fetch_sites not in ([], ["same-origin"], ["none"])
            )
        ):
            response = JSONResponse({"detail": "Cross-origin requests are blocked."}, status_code=403)
        elif self.shared and not _authenticated(headers, self.shared.credential_digest):
            response = JSONResponse(
                {"detail": "Operator authentication is required."},
                status_code=401,
                headers={"WWW-Authenticate": 'Basic realm="PACS Perde"'},
            )
        else:
            await self.app({**scope, "scheme": scheme}, receive, send_private)
            return

        await response(scope, receive, send_private)
