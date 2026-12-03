"""Allowlisted crash metadata for Sentry. Content is discarded, not regex-redacted.

Request bodies, query strings, headers, breadcrumbs, SQL, free-text messages, exception values,
stack locals/source, attachments metadata, user identity and arbitrary tags/contexts are excluded.
This controls Sentry error events only. Console/platform logs and other vendors need separate review.
"""
from __future__ import annotations
import re

_IDENTIFIER = re.compile(r'^[A-Za-z_][A-Za-z_0-9.<>:\[\]-]{0,119}$')
_CODE_PATH = re.compile(r'^(?:src/)?(?:pmo_agents|webapp)/[A-Za-z_0-9/.-]+\.py$')
_HEX32 = re.compile(r'^[0-9a-f]{32}$')
_COMPONENT = re.compile(r'^(?:webapp|worker|cli:[a-z_]{1,60})$')
# One MCP tool call's random correlation ID and the tool's fixed name: no content, so they may travel with an error and
# be matched to the audit event of the same request (mcp_audit.py).
_MCP_REQUEST_ID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
_MCP_TOOL = re.compile(r'^[a-z][a-z_]{0,59}$')


def _identifier(value, fallback='Error'):
    return value if isinstance(value, str) and _IDENTIFIER.fullmatch(value) else fallback


def before_send(event, hint):
    """Unexpected event shapes are dropped rather than falling back to the original payload."""
    try:
        return _scrub_event(event)
    except (AttributeError, TypeError, ValueError, KeyError):
        return None


def _scrub_event(event):
    """Rebuild the event from a small schema. No exception text or arbitrary metadata survives."""
    if not isinstance(event, dict):
        return None
    values = event.get('exception', {}).get('values', [])
    if not isinstance(values, list) or not values:
        return None  # unstructured capture_message/log events cannot carry arbitrary user content
    clean_values = []
    for value in values[:10]:
        if not isinstance(value, dict):
            continue
        clean = {'type': _identifier(value.get('type')), 'value': 'Exception details withheld by privacy policy.'}
        frames = []
        for frame in (value.get('stacktrace') or {}).get('frames', [])[-40:]:
            filename = frame.get('filename', '')
            if not isinstance(filename, str):
                continue
            filename = filename.replace('\\', '/')
            # SDKs often supply absolute paths. Retain only repository-owned code paths.
            match = re.search(r'(?:^|/)((?:src/)?(?:pmo_agents|webapp)/.+)$', filename)
            filename = match.group(1) if match else filename
            if not _CODE_PATH.fullmatch(filename) or '..' in filename.split('/'):
                continue
            f = {'filename': filename, 'function': _identifier(frame.get('function'), '<unknown>')}
            if type(frame.get('lineno')) is int and 0 < frame['lineno'] < 10_000_000:
                f['lineno'] = frame['lineno']
            frames.append(f)
        if frames:
            clean['stacktrace'] = {'frames': frames}
        clean_values.append(clean)
    if not clean_values:
        return None
    clean = {'platform': 'python', 'exception': {'values': clean_values}}
    if isinstance(event.get('event_id'), str) and _HEX32.fullmatch(event['event_id']):
        clean['event_id'] = event['event_id']
    if event.get('level') in {'fatal', 'error', 'warning', 'info', 'debug'}:
        clean['level'] = event['level']
    if event.get('environment') in {'local', 'test', 'staging', 'production'}:
        clean['environment'] = event['environment']
    tags = event.get('tags') or {}
    if isinstance(tags, list):  # the SDK can serialize tags as [key, value] pairs
        tags = {k: v for k, v in (t for t in tags if isinstance(t, (list, tuple)) and len(t) == 2)}
    keep = {}
    for key, pattern in (('component', _COMPONENT), ('mcp_request_id', _MCP_REQUEST_ID), ('mcp_tool', _MCP_TOOL)):
        value = tags.get(key)
        if isinstance(value, str) and pattern.fullmatch(value):
            keep[key] = value
    if keep:
        clean['tags'] = keep
    return clean


def drop_transaction(event, hint):
    # Performance spans can contain SQL, URLs, model prompts, and third-party request details.
    return None


# Error-event callbacks do not cover attachments or other envelope item types. Gate the transport
# too, so a future integration cannot bypass the policy by attaching a file to a scrubbed event.
from sentry_sdk.envelope import Envelope, Item, PayloadRef
from sentry_sdk.transport import HttpTransport


def filter_envelope(envelope):
    items = []
    for item in envelope.items:
        kind = item.headers.get('type')
        if kind == 'event':
            clean = before_send(item.payload.json, {})
        elif kind == 'check_in':
            # Preserve the existing worker heartbeat using its fixed application-owned monitor.
            data = item.payload.json
            if not isinstance(data, dict) or data.get('monitor_slug') != 'worker-tick':
                continue
            if data.get('status') not in {'in_progress', 'ok', 'error'}:
                continue
            identifier = data.get('check_in_id', '').replace('-', '')
            if not _HEX32.fullmatch(identifier):
                continue
            clean = {'check_in_id': identifier, 'monitor_slug': 'worker-tick', 'status': data['status']}
            if data.get('environment') in {'local', 'test', 'staging', 'production'}:
                clean['environment'] = data['environment']
            if type(data.get('duration')) in (int, float) and 0 <= data['duration'] < 86400:
                clean['duration'] = data['duration']
            schedule = (data.get('monitor_config') or {}).get('schedule') or {}
            if schedule.get('type') == 'interval' and schedule.get('unit') == 'minute' and type(schedule.get('value')) is int and 1 <= schedule['value'] <= 1440:
                clean['monitor_config'] = {'schedule': {'type': 'interval', 'unit': 'minute', 'value': schedule['value']}}
        else:
            continue  # no attachments, transactions, profiles, sessions, logs or replays
        if clean is not None:
            items.append(Item(payload=PayloadRef(json=clean), type=kind))
    return Envelope(items=items)  # no trace baggage or arbitrary original envelope headers


class ContentFreeTransport(HttpTransport):
    def capture_envelope(self, envelope):
        try:
            clean = filter_envelope(envelope)
        except (AttributeError, TypeError, ValueError, KeyError):
            return  # fail closed on a new/unrecognized SDK payload shape
        if clean.items:
            super().capture_envelope(clean)
