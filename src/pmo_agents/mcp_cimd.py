"""Public-client CIMD discovery. No credentials, proxies, redirects or secondary URL fetches.

Implements the draft-00 profile referenced by MCP 2026-07-28. The socket is opened to a
validated numeric address, while HTTP Host and TLS hostname verification retain the original
hostname. Checking DNS and then asking an ordinary HTTP client to resolve it again is unsafe.
"""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from contextvars import ContextVar
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import ipaddress
import json
import socket
import ssl
import threading
import time
from urllib.parse import unquote, urlsplit

import httpcore
from mcp.shared.auth import OAuthClientInformationFull
from pydantic import ValidationError

MAX_BYTES = 16384
MAX_SECONDS = 8.0
MAX_CACHE_SECONDS = 300
_dns_workers = ThreadPoolExecutor(max_workers=4, thread_name_prefix="cimd-dns")
_dns_slots = threading.BoundedSemaphore(4)
_fetch_slots = threading.BoundedSemaphore(4)
# Set only after literal redirect validation and reset for every HTTP request, including failures.
request_redirect: ContextVar[str | None] = ContextVar("cimd_request_redirect", default=None)


class CimdError(ValueError):
    """A fixed reason code, safe to report without metadata or network details."""


class CimdClientInfo(OAuthClientInformationFull):
    cimd_redirect_uris: list[str]


def _is_public(address) -> bool:
    if (not address.is_global or address.is_multicast or address.is_reserved
            or address.is_unspecified or address.is_loopback or address.is_link_local):
        return False
    if address.version == 6:
        # Do not let transition mechanisms encode an otherwise forbidden IPv4 destination.
        if address.sixtofour or address.teredo or address in ipaddress.ip_network("64:ff9b::/96") or address in ipaddress.ip_network("64:ff9b:1::/48"):
            return False
        if address.ipv4_mapped:
            return _is_public(address.ipv4_mapped)
    return True


def validate_url(url: str) -> str:
    if not isinstance(url, str) or len(url) > 2048 or not url.isascii():
        raise CimdError("invalid_url")
    if any(ord(c) <= 32 or ord(c) == 127 for c in url) or "\\" in url:
        raise CimdError("invalid_url")
    try:
        p = urlsplit(url)
        if (p.scheme != "https" or not p.hostname or p.username is not None or p.password is not None
                or p.fragment or p.query or "#" in url or "?" in url or p.path in ("", "/")
                or p.port not in (None, 443)):
            raise CimdError("invalid_url")
        if any(part in (".", "..") for part in unquote(p.path).split("/")):
            raise CimdError("invalid_url")
        host = p.hostname.rstrip(".").lower()
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise CimdError("non_public_host")
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            if not _is_public(address):
                raise CimdError("non_public_host")
        return host
    except (ValueError, UnicodeError) as exc:
        if isinstance(exc, CimdError):
            raise
        raise CimdError("invalid_url") from None


def _public_addresses(host: str, port: int, timeout: float) -> list[str]:
    if not _dns_slots.acquire(blocking=False):
        raise CimdError("dns_busy")
    try:
        future = _dns_workers.submit(socket.getaddrinfo, host, port, type=socket.SOCK_STREAM)
    except Exception:
        _dns_slots.release()
        raise
    future.add_done_callback(lambda _: _dns_slots.release())
    try:
        rows = future.result(timeout=min(2.0, timeout))
    except (FutureTimeout, OSError):
        raise CimdError("dns_failed") from None
    addresses = list(dict.fromkeys(row[4][0] for row in rows))
    if not addresses:
        raise CimdError("dns_failed")
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not _is_public(ip):
            raise CimdError("non_public_address")
    return addresses


class _DeadlineStream(httpcore.NetworkStream):
    def __init__(self, stream, deadline):
        self.stream, self.deadline = stream, deadline

    def _timeout(self, timeout):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise httpcore.ReadTimeout("CIMD deadline")
        return min(left, 2.0, timeout if timeout is not None else 2.0)

    def read(self, max_bytes, timeout=None):
        return self.stream.read(max_bytes, timeout=self._timeout(timeout))

    def write(self, buffer, timeout=None):
        return self.stream.write(buffer, timeout=self._timeout(timeout))

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        return _DeadlineStream(self.stream.start_tls(ssl_context, server_hostname, self._timeout(timeout)), self.deadline)

    def close(self):
        self.stream.close()

    def get_extra_info(self, info):
        return self.stream.get_extra_info(info)


class _PublicBackend(httpcore.SyncBackend):
    def __init__(self, deadline):
        self.deadline = deadline

    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        addresses = _public_addresses(host, port, max(.001, self.deadline - time.monotonic()))
        # Numeric destination prevents a second DNS lookup from selecting an internal address.
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise CimdError("fetch_timeout")
        stream = super().connect_tcp(addresses[0], port, timeout=min(2.0, remaining), socket_options=socket_options)
        return _DeadlineStream(stream, self.deadline)


def _download(url: str) -> tuple[bytes, dict[str, str]]:
    validate_url(url)
    if not _fetch_slots.acquire(blocking=False):
        raise CimdError("fetch_busy")
    try:
        backend = _PublicBackend(time.monotonic() + MAX_SECONDS)
        with httpcore.ConnectionPool(ssl_context=ssl.create_default_context(), network_backend=backend,
                                     max_connections=1, max_keepalive_connections=0, retries=0) as pool:
            with pool.stream("GET", url, headers={"Accept": "application/json", "Accept-Encoding": "identity",
                                                  "User-Agent": "Ondatrace-CIMD/1.0"},
                             extensions={"timeout": {"connect": 2.0, "read": 2.0, "write": 2.0, "pool": 1.0}}) as response:
                if response.status != 200:
                    raise CimdError("fetch_status")  # Redirects are never followed, even to another public host.
                headers = {}
                for key, value in response.headers:
                    key, value = key.decode("ascii").lower(), value.decode("latin-1")
                    headers[key] = headers[key] + "," + value if key in headers else value
                media = headers.get("content-type", "").split(";", 1)[0].strip().lower()
                if media != "application/json" and not (media.startswith("application/") and media.endswith("+json")):
                    raise CimdError("content_type")
                if headers.get("content-encoding", "identity").lower() != "identity":
                    raise CimdError("content_encoding")
                body = bytearray()
                for chunk in response.iter_stream():
                    if len(body) + len(chunk) > MAX_BYTES:
                        raise CimdError("too_large")
                    body.extend(chunk)
                return bytes(body), headers
    except (httpcore.NetworkError, httpcore.TimeoutException, httpcore.ProtocolError, ssl.SSLError, OSError):
        raise CimdError("fetch_failed") from None
    finally:
        _fetch_slots.release()


def cache_seconds(headers: dict[str, str]) -> int:
    directives = [v.strip().lower().partition("=") for v in headers.get("cache-control", "").split(",")]
    if any(key.strip() in ("no-store", "no-cache", "private") for key, _, _ in directives) or "vary" in headers:
        return 0
    ages = [value.strip().strip('"') for key, _, value in directives if key.strip() == "max-age"]
    try:
        age = max(0, int(headers.get("age", "0")))
        now = datetime.now(timezone.utc)
        date = parsedate_to_datetime(headers["date"]) if "date" in headers else now
        if date.tzinfo is None:
            return 0
        age = max(age, max(0, int((now - date).total_seconds())))
        if len(ages) > 1:
            return 0
        if ages:
            lifetime = int(ages[0])
        elif "expires" in headers:
            lifetime = int((parsedate_to_datetime(headers["expires"]) - date).total_seconds())
        else:
            lifetime = 60
        return max(0, min(MAX_CACHE_SECONDS, lifetime - age))
    except (ValueError, TypeError, OverflowError):
        return 0


def fetch_client(client_id: str) -> tuple[OAuthClientInformationFull, int]:
    """Fetch and validate a public client. Database persistence and consent live in mcp_auth."""
    body, headers = _download(client_id)
    try:
        data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_invalid_constant)
    except (ValueError, UnicodeError, RecursionError):
        raise CimdError("invalid_json") from None
    from pmo_agents.mcp_auth import MAX_REDIRECT_URIS, SCOPES, allowed_redirect, display_client_name
    if not isinstance(data, dict) or data.get("client_id") != client_id:
        raise CimdError("client_id_mismatch")
    name, redirects = data.get("client_name"), data.get("redirect_uris")
    if not isinstance(name, str) or not name.strip() or display_client_name(name) != name:
        raise CimdError("invalid_name")
    try:
        valid_redirects = (isinstance(redirects, list) and 1 <= len(redirects) <= MAX_REDIRECT_URIS
            and all(isinstance(u, str) and u.isascii() and len(u) <= 2048
                    and not any(c.isspace() or ord(c) < 32 for c in u)
                    and "\\" not in u and allowed_redirect(u) for u in redirects))
    except ValueError:
        valid_redirects = False
    if not valid_redirects:
        raise CimdError("invalid_redirects")
    if any(k in data for k in ("client_secret", "client_secret_expires_at")):
        raise CimdError("shared_secret_forbidden")
    if data.get("token_endpoint_auth_method", "none") != "none":
        raise CimdError("unsupported_auth_method")
    grants = data.get("grant_types", ["authorization_code", "refresh_token"])
    if (not isinstance(grants, list) or "authorization_code" not in grants
            or any(g not in ("authorization_code", "refresh_token") for g in grants)
            or data.get("response_types", ["code"]) != ["code"]):
        raise CimdError("unsupported_flow")
    # Deliberately don't load client_uri, logo_uri, jwks_uri, or any other supplied URL.
    # Metadata is a description, never a grant: the person still approves read/suggest separately.
    try:
        info = CimdClientInfo(client_id=client_id, client_name=name, redirect_uris=redirects, cimd_redirect_uris=redirects,
            token_endpoint_auth_method="none", grant_types=grants, response_types=["code"], scope=" ".join(SCOPES))
    except ValidationError:
        raise CimdError("invalid_metadata") from None
    return info, cache_seconds(headers)


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _invalid_constant(value):
    raise ValueError("non-JSON constant")
