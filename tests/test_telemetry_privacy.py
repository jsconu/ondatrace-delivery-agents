"""Synthetic sensitive data must not reach the Sentry event payload."""
import json
import pytest
import sentry_sdk
from pmo_agents.observability import DATA_COLLECTION
from sentry_sdk.transport import Transport

from pmo_agents.telemetry_privacy import before_send, drop_transaction

@pytest.fixture(autouse=True)
def restore_sdk_client():
    scope = sentry_sdk.get_global_scope()
    original = scope.client
    try:
        yield
    finally:
        scope.set_client(original)


CANARY = 'Patient Jane Example MRN 123456; secret-token-value'


def dirty_event():
    return {
        'event_id': 'a' * 32, 'level': 'error', 'environment': 'test',
        'message': CANARY, 'logentry': {'formatted': CANARY}, 'user': {'email': CANARY},
        'request': {'url': 'https://example.invalid/?patient=' + CANARY, 'data': CANARY, 'headers': {'Authorization': CANARY}},
        'breadcrumbs': {'values': [{'message': CANARY, 'data': {'sql': CANARY}}]},
        'extra': {'payload': CANARY}, 'contexts': {'trace': {'description': CANARY}},
        'tags': {'component': 'webapp', 'source': CANARY}, 'transaction': CANARY,
        'exception': {'values': [{'type': 'ValueError', 'value': CANARY, 'mechanism': {'data': CANARY},
          'stacktrace': {'frames': [{'filename': '/app/src/pmo_agents/project_evidence.py', 'function': 'extract_proposals', 'lineno': 42,
            'vars': {'body': CANARY}, 'context_line': CANARY, 'pre_context': [CANARY], 'post_context': [CANARY], 'abs_path': CANARY}]}}]},
    }


def test_only_diagnostic_metadata_survives():
    original = dirty_event()
    clean = before_send(original, {'exc_info': CANARY})
    assert CANARY not in json.dumps(clean)
    assert clean['exception']['values'][0]['type'] == 'ValueError'
    assert clean['exception']['values'][0]['stacktrace']['frames'] == [
        {'filename': 'src/pmo_agents/project_evidence.py', 'function': 'extract_proposals', 'lineno': 42}]
    assert clean['tags'] == {'component': 'webapp'}
    assert original['user']['email'] == CANARY  # no mutation of the app's event


@pytest.mark.parametrize('payload', [None, {}, {'message': CANARY}, {'exception': CANARY}, {'exception': {'values': CANARY}}, {'exception': {'values': [None]}}, {'exception': {'values': [{'stacktrace': CANARY}]}}])
def test_unknown_or_unstructured_events_are_dropped(payload):
    assert before_send(payload, {}) is None


def test_performance_transactions_are_dropped():
    assert drop_transaction({'spans': [{'description': CANARY}]}, {}) is None


def test_source_filenames_outside_product_code_are_not_sent():
    event = dirty_event()
    event['exception']['values'][0]['stacktrace']['frames'][0]['filename'] = '/uploads/patient_jane.py'
    clean = before_send(event, {})
    assert 'patient_jane' not in json.dumps(clean)
    assert 'stacktrace' not in clean['exception']['values'][0]


def test_real_sdk_event_is_scrubbed_before_recording_transport():
    class Recording(Transport):
        events = []
        def capture_envelope(self, envelope):
            for item in envelope.items:
                if item.headers.get('type') == 'event':
                    self.events.append(item.payload.json)
    transport = Recording({'dsn': 'https://public@localhost/1'})
    sentry_sdk.init(dsn='https://public@localhost/1', transport=transport, before_send=before_send,
                    data_collection=DATA_COLLECTION, max_request_body_size='never')
    with sentry_sdk.new_scope() as scope:
        scope.set_user({'email': CANARY})
        scope.set_extra('body', CANARY)
        sentry_sdk.add_breadcrumb(message=CANARY)
        try:
            raise ValueError(CANARY)
        except ValueError:
            sentry_sdk.capture_exception()
        sentry_sdk.flush()
    assert len(transport.events) == 1
    assert CANARY not in json.dumps(transport.events)
    assert transport.events[0]['exception']['values'][0]['type'] == 'ValueError'


def test_envelope_gate_drops_attachments_transactions_and_baggage():
    from sentry_sdk.envelope import Envelope, Item, PayloadRef
    from pmo_agents.telemetry_privacy import filter_envelope
    envelope = Envelope(headers={'trace': {'user': CANARY}}, items=[
        Item(PayloadRef(json=dirty_event()), type='event'),
        Item(CANARY.encode(), type='attachment', filename='private-record.txt'),
        Item(PayloadRef(json={'spans': [CANARY]}), type='transaction'),
        Item(PayloadRef(json={'message': CANARY}), type='log'),
    ])
    clean = filter_envelope(envelope)
    assert [i.headers['type'] for i in clean.items] == ['event']
    assert CANARY.encode() not in clean.serialize()
    assert clean.headers == {}


def test_existing_worker_heartbeat_survives_without_extra_content():
    from sentry_sdk.envelope import Envelope, Item, PayloadRef
    from pmo_agents.telemetry_privacy import filter_envelope
    data = {'check_in_id': 'a' * 32, 'monitor_slug': 'worker-tick', 'status': 'ok', 'duration': 2.1,
            'environment': 'production', 'extra': CANARY,
            'monitor_config': {'schedule': {'type': 'interval', 'unit': 'minute', 'value': 5}, 'name': CANARY}}
    clean = filter_envelope(Envelope(items=[Item(PayloadRef(json=data), type='check_in')]))
    assert len(clean.items) == 1 and clean.items[0].payload.json['monitor_slug'] == 'worker-tick'
    assert CANARY.encode() not in clean.serialize()


def test_configured_transport_gates_the_real_send_boundary(monkeypatch):
    from sentry_sdk.envelope import Envelope, Item, PayloadRef
    from pmo_agents.telemetry_privacy import ContentFreeTransport
    from sentry_sdk.transport import HttpTransport
    recorded = []
    monkeypatch.setattr(HttpTransport, 'capture_envelope', lambda self, envelope: recorded.append(envelope))
    # No network worker is needed to exercise the overridden boundary.
    transport = object.__new__(ContentFreeTransport)
    transport.capture_envelope(Envelope(items=[Item(CANARY.encode(), type='attachment')]))
    assert recorded == []
    transport.capture_envelope(Envelope(items=[Item(PayloadRef(json=dirty_event()), type='event')]))
    assert len(recorded) == 1 and CANARY.encode() not in recorded[0].serialize()


def _event_with_tags(tags):
    event = dirty_event()
    event['tags'] = tags
    return before_send(event, {})


def test_only_the_request_id_and_tool_name_travel_as_extra_tags():
    request_id = '0f8fad5b-d9cb-469f-a165-70867728950e'
    clean = _event_with_tags({'component': 'webapp', 'mcp_request_id': request_id, 'mcp_tool': 'get_project_status',
                              'email': CANARY, 'org_name': CANARY})
    assert clean['tags'] == {'component': 'webapp', 'mcp_request_id': request_id, 'mcp_tool': 'get_project_status'}
    assert CANARY not in json.dumps(clean)


@pytest.mark.parametrize('tags', [
    {'mcp_request_id': CANARY}, {'mcp_request_id': 'not-a-uuid'}, {'mcp_tool': CANARY},
    {'mcp_tool': 'Has Spaces And Content'}, {'mcp_request_id': ['0f8fad5b-d9cb-469f-a165-70867728950e']},
])
def test_hostile_values_for_the_allowed_tags_are_dropped(tags):
    clean = _event_with_tags(tags)
    assert 'tags' not in clean and CANARY not in json.dumps(clean)


def test_a_failing_mcp_tool_reports_its_request_id_to_sentry_and_the_audit_trail(pg_conn, org_id, member_id, monkeypatch):
    import asyncio
    from contextlib import contextmanager
    from pmo_agents import mcp_server
    from pmo_agents.mcp_server import build_server

    class Recording(Transport):
        events = []
        def capture_envelope(self, envelope):
            for item in envelope.items:
                if item.headers.get('type') == 'event':
                    self.events.append(item.payload.json)

    @contextmanager
    def connect():
        yield pg_conn
    monkeypatch.setattr(mcp_server, 'list_projects', lambda *a, **k: (_ for _ in ()).throw(RuntimeError(CANARY)))
    server = build_server(connect=connect, identity=lambda: (org_id, member_id, frozenset({'read'})))
    transport = Recording({'dsn': 'https://public@localhost/1'})
    sentry_sdk.init(dsn='https://public@localhost/1', transport=transport, before_send=before_send,
                    data_collection=DATA_COLLECTION, max_request_body_size='never')
    with sentry_sdk.new_scope():
        try:
            asyncio.run(server.call_tool('list_projects', {}))
        except Exception as exc:  # the tool raised; the SDK wraps it for the caller
            sentry_sdk.capture_exception(exc.__cause__ or exc)
        sentry_sdk.flush()
    (event,) = transport.events
    audit = pg_conn.execute("SELECT request_id, outcome FROM mcp_audit_events").fetchone()
    assert audit['outcome'] == 'failed'
    assert event['tags']['mcp_request_id'] == str(audit['request_id']) and event['tags']['mcp_tool'] == 'list_projects'
    assert CANARY not in json.dumps(event)


def test_sentry_collection_rejects_private_data_at_source():
    sentry_sdk.init(dsn=None, data_collection=DATA_COLLECTION)
    policy = sentry_sdk.get_client().options["data_collection"]
    assert not policy["user_info"] and not policy["stack_frame_variables"]
    assert not policy["database_query_data"] and not policy["queues"]
    assert policy["http_bodies"] == []
    assert policy["http_headers"]["request"]["mode"] == "off"
    assert policy["cookies"]["mode"] == policy["url_query_params"]["mode"] == "off"
    for category in ("gen_ai", "mcp", "graphql"):
        assert not any(policy[category].values())
