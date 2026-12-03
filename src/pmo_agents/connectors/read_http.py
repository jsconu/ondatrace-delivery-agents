"""Bounded read-only paging; never forward credentials to a provider-supplied foreign URL."""
from html.parser import HTMLParser
from hashlib import sha256
from urllib.parse import unquote, urljoin, urlsplit

from pmo_agents.connectors.errors import ConnectorError


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden += 1
        if tag in ('p', 'div', 'br', 'li', 'tr'):
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if tag in ('script', 'style') and self.hidden:
            self.hidden -= 1
        if tag in ('p', 'div', 'li', 'tr'):
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def plain_body(body: dict | None) -> str:
    body = body or {}
    text = body.get('content') or ''
    if (body.get('contentType') or '').lower() == 'html':
        parser = _Text()
        parser.feed(text)
        return '\n'.join(line.strip() for line in ''.join(parser.parts).splitlines() if line.strip())
    return text


def safe_next(url: str, origin: str, prefix: str) -> str:
    full = urljoin(origin + '/', url)
    parsed = urlsplit(full)
    expected = urlsplit(origin)
    path = unquote(parsed.path)
    if (parsed.scheme != 'https' or parsed.netloc != expected.netloc or parsed.username or parsed.password
            or parsed.fragment or not (path == prefix or path.startswith(prefix if prefix.endswith('/') else prefix + '/')) or '\\' in full
            or '..' in path.split('/') or any(ord(c) < 32 for c in full)):
        raise ConnectorError('Provider returned an unsafe pagination link')
    return full


class ExpiredSignalCursor(ConnectorError):
    """A known provider cursor expiration; restart from the same completed-sync watermark."""


class ChangedSignalScan(ConnectorError):
    """A version change invalidated numbered pages; replay even an initial partial scan."""


class ExpiredSignalAuth(ConnectorError):
    """The provider explicitly rejected an otherwise valid stored session/token as expired."""


def read_page(client, url, headers, *, origin, prefix, seen, params=None, salesforce=False):
    """Read one guarded page, retaining cycle-wide loop detection across bounded syncs."""
    url = safe_next(url, origin, prefix)
    fingerprint = sha256(url.encode()).hexdigest()
    if fingerprint in seen:
        raise ConnectorError('Provider repeated a pagination link')
    # Bound encrypted progress metadata as well as work per invocation.
    if len(seen) >= 10000:
        raise ConnectorError('Source scan exceeded 10,000 requests; completed cursor was not advanced')
    response = client.get(url, headers=headers, params=params, follow_redirects=False)
    if salesforce and response.status_code in (400, 401, 404):
        errors = response.json()
        if isinstance(errors, list):
            codes = {e.get('errorCode') for e in errors if isinstance(e, dict)}
            if 'INVALID_SESSION_ID' in codes:
                raise ExpiredSignalAuth('Salesforce access token expired')
            if 'INVALID_QUERY_LOCATOR' in codes:
                raise ExpiredSignalCursor('Salesforce query cursor expired')
    if not salesforce and response.status_code == 401:
        # An expired or revoked token; a source that can renew its token retries once.
        raise ExpiredSignalAuth('Provider rejected the access token')
    if response.is_error or response.is_redirect:
        raise ConnectorError(f'Native source read failed (HTTP {response.status_code})')
    data = response.json()
    if not isinstance(data, dict):
        raise ConnectorError('Provider returned an invalid page')
    seen.append(fingerprint)
    return data


def pages(client, url: str, headers: dict, *, origin: str, prefix: str, params=None,
          rows_key='value', next_key='@odata.nextLink', max_pages=100):
    seen = set()
    for _ in range(max_pages):
        url = safe_next(url, origin, prefix)
        if url in seen:
            raise ConnectorError('Provider repeated a pagination link')
        seen.add(url)
        response = client.get(url, headers=headers, params=params, follow_redirects=False)
        response.raise_for_status()
        data = response.json()
        yield from data.get(rows_key, [])
        url = data.get(next_key)
        if not url:
            return
        params = None
    raise ConnectorError('Provider pagination limit reached; sync cursor was not advanced')
