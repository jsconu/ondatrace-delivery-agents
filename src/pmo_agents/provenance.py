"""Safe source links. URLs describe evidence; they are never fetched or used as instructions here."""
from urllib.parse import parse_qsl, urlsplit


def source_url(value) -> str | None:
    if not isinstance(value, str) or not value or len(value) > 4096:
        return None
    if any(ord(c) < 32 for c in value) or '\\' in value:
        return None
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ('https', 'http') or not parsed.hostname or parsed.username or parsed.password:
            return None
        if any(k.casefold() in {'access_token', 'token', 'authorization', 'client_secret', 'password', 'api_key', 'sig'}
               for k, _ in parse_qsl(parsed.query)):
            return None
        parsed.port  # rejects malformed ports
    except ValueError:
        return None
    return value
