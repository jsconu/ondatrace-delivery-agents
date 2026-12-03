"""CIMD's untrusted network and metadata boundary, independent of OAuth storage."""
import json
import time

import httpcore
import pytest

from pmo_agents import mcp_cimd as cimd

URL = "https://assistant.example/client.json"


def document(**changes):
    return {"client_id": URL, "client_name": "Test assistant", "redirect_uris": ["http://localhost:5555/callback"],
            "token_endpoint_auth_method": "none", **changes}


@pytest.mark.parametrize("url", ["http://assistant.example/client.json", "https://assistant.example",
    "https://assistant.example/", "https://assistant.example/a/../client.json", "https://assistant.example/%2e%2e/client.json",
    "https://user@assistant.example/client.json", URL + "#x", URL + "?x=1", URL + "?", URL + "#",
    "https://localhost/client.json", "https://a.local/client.json", "https://a.internal/client.json",
    "https://127.0.0.1/client.json", "https://169.254.169.254/latest/meta-data", "https://[::1]/client.json",
    "https://[::ffff:127.0.0.1]/client.json", "https://assistant.example:8443/client.json", URL + "\n",
    "https://assistant.example\\@localhost/client.json"])
def test_unsafe_metadata_url_is_rejected_before_network(url, monkeypatch):
    monkeypatch.setattr(cimd.socket, "getaddrinfo", lambda *a, **k: pytest.fail("must not resolve"))
    with pytest.raises(cimd.CimdError):
        cimd.validate_url(url)


@pytest.mark.parametrize("addresses", [["127.0.0.1"], ["10.0.0.1"], ["169.254.169.254"], ["::1"],
    ["fc00::1"], ["93.184.216.34", "192.168.1.1"], ["::ffff:10.0.0.1"], ["224.0.0.1"],
    ["ff02::1"], ["64:ff9b::a00:1"], ["2002:7f00:1::"]])
def test_dns_private_and_mixed_answers_are_refused(addresses, monkeypatch):
    monkeypatch.setattr(cimd.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, (ip, 443)) for ip in addresses])
    with pytest.raises(cimd.CimdError, match="non_public_address"):
        cimd._public_addresses("assistant.example", 443, 1)


def test_socket_destination_is_pinned_but_tls_retains_original_hostname(monkeypatch):
    calls = []
    class Stream:
        def start_tls(self, context, server_hostname, timeout):
            calls.append(("tls", server_hostname))
            return self
    monkeypatch.setattr(cimd, "_public_addresses", lambda *a: ["93.184.216.34"])
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", lambda self, host, port, **kw: calls.append((host, port)) or Stream())
    stream = cimd._PublicBackend(time.monotonic() + 5).connect_tcp("assistant.example", 443)
    stream.start_tls(None, "assistant.example", 2)
    assert calls == [("93.184.216.34", 443), ("tls", "assistant.example")]


def test_total_deadline_prevents_slow_drip_reads():
    class Stream:
        def read(self, *a, **k):
            pytest.fail("expired stream must not read")
    with pytest.raises(httpcore.ReadTimeout):
        cimd._DeadlineStream(Stream(), time.monotonic() - 1).read(10, 2)


def test_dns_wait_is_bounded_without_releasing_a_still_running_dns_slot(monkeypatch):
    from concurrent.futures import Future
    future = Future()
    class Workers:
        def submit(self, *a, **kw): return future
    monkeypatch.setattr(cimd, '_dns_workers', Workers())
    try:
        with pytest.raises(cimd.CimdError, match='dns_failed'):
            cimd._public_addresses('assistant.example', 443, .001)
    finally:
        future.set_result([])  # a finished resolver releases its slot, not the timed-out caller


def test_saturated_fetches_fail_closed_without_starting_another_request():
    for _ in range(4):
        assert cimd._fetch_slots.acquire(blocking=False)
    try:
        with pytest.raises(cimd.CimdError, match='fetch_busy'):
            cimd._download(URL)
    finally:
        for _ in range(4): cimd._fetch_slots.release()


@pytest.mark.parametrize("changes", [{"client_id": URL + "x"}, {"client_name": ""}, {"client_name": "Trusted\u202e"},
    {"client_name": "x" * 101}, {"redirect_uris": []}, {"redirect_uris": ["http://evil.example/callback"]},
    {"redirect_uris": ["https://ok.example/callback\n"]}, {"redirect_uris": ["https://user:pass@ok.example/callback"]},
    {"redirect_uris": ["https://["]}, {"redirect_uris": ["https://ok.example:bad/callback"]},
    {"client_secret": "secret"}, {"client_secret_expires_at": 0}, {"token_endpoint_auth_method": "client_secret_post"},
    {"token_endpoint_auth_method": "private_key_jwt"}, {"grant_types": ["client_credentials"]},
    {"response_types": ["token"]}])
def test_invalid_or_privileged_metadata_is_refused(changes, monkeypatch):
    monkeypatch.setattr(cimd, "_download", lambda url: (json.dumps(document(**changes)).encode(), {}))
    with pytest.raises(cimd.CimdError):
        cimd.fetch_client(URL)


@pytest.mark.parametrize("body", [b'[]', b'null', b'{', b'{"client_id":"x","client_id":"y"}', b'\xff',
    b'[' * 2000 + b']' * 2000, b'{"x": NaN}'])
def test_malformed_and_duplicate_key_documents_fail_closed(body, monkeypatch):
    monkeypatch.setattr(cimd, "_download", lambda url: (body, {}))
    with pytest.raises(cimd.CimdError):
        cimd.fetch_client(URL)


def test_valid_public_client_does_not_follow_secondary_urls_or_accept_a_secret(monkeypatch):
    calls = []
    def download(url):
        calls.append(url)
        return json.dumps(document(logo_uri="http://169.254.169.254/", jwks_uri="http://localhost/")).encode(), {"cache-control": "max-age=9999"}
    monkeypatch.setattr(cimd, "_download", download)
    info, ttl = cimd.fetch_client(URL)
    assert calls == [URL] and ttl == 300
    assert info.client_secret is None and info.token_endpoint_auth_method == "none"
    assert str(info.redirect_uris[0]) == "http://localhost:5555/callback"


@pytest.mark.parametrize("headers,expected", [({}, 60), ({"cache-control": "no-store, max-age=90"}, 0),
    ({"cache-control": "no-cache"}, 0), ({"cache-control": "max-age=40", "age": "15"}, 25),
    ({"cache-control": "max-age=0"}, 0), ({"cache-control": "max-age=abc"}, 0),
    ({"cache-control": "max-age=100", "vary": "*"}, 0),
    ({"cache-control": "private, max-age=100"}, 0), ({"cache-control": 'private="field", max-age=100'}, 0),
    ({"cache-control": "max-age = 0"}, 0), ({"cache-control": "max-age=30, max-age=90"}, 0),
    ({"cache-control": "max-age=9999", "age": "500"}, 300),
    ({"expires": "Thu, 01 Jan 1970 00:00:00 GMT"}, 0)])
def test_cache_controls_are_bounded_and_respected(headers, expected):
    assert cimd.cache_seconds(headers) == expected


@pytest.mark.parametrize("status,headers,chunks", [(302, [(b'location', b'http://127.0.0.1/')], []),
    (200, [(b'content-type', b'text/html')], [b'{}']),
    (200, [(b'content-type', b'application/json'), (b'content-encoding', b'gzip')], [b'{}']),
    (200, [(b'content-type', b'application/json')], [b'x' * 10000, b'y' * 10000])])
def test_redirect_encoding_and_streamed_size_limits(status, headers, chunks, monkeypatch):
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def iter_stream(self): return iter(chunks)
    response = Response()
    response.status, response.headers = status, headers
    class Pool:
        def __init__(self, **kwargs):
            assert isinstance(kwargs['network_backend'], cimd._PublicBackend)
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def stream(self, method, url, **kwargs): return response
    monkeypatch.setattr(httpcore, "ConnectionPool", Pool)
    with pytest.raises(cimd.CimdError):
        cimd._download(URL)
