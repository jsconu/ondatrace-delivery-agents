from datetime import datetime, timezone

import httpx
import pytest

from pmo_agents.calendar_sync.microsoft_client import MicrosoftCalendarClient
from pmo_agents.calendar_sync.errors import CalendarAuthError
from pmo_agents.connectors.errors import ConnectorError

_REAL_HTTPX_CLIENT = httpx.Client


def _client_factory(handler):
    class Factory:
        def __init__(self, *args, **kwargs):
            self._client = _REAL_HTTPX_CLIENT(transport=httpx.MockTransport(handler), timeout=30.0)

        def __enter__(self):
            return self._client

        def __exit__(self, *args):
            self._client.close()
    return Factory


def test_transcript_reader_resolves_join_url_reads_vtt_and_encodes_ids(monkeypatch):
    requests = []

    def handler(request):
        requests.append(request)
        path = request.url.path
        if path.endswith('/me/calendarView'):
            return httpx.Response(200, json={'value': [{
                'id': 'event-1', 'subject': 'Atlas steering', 'isOnlineMeeting': True,
                'onlineMeeting': {'joinUrl': 'https://teams.microsoft.com/l/meetup-join/abc'},
                'start': {'dateTime': '2026-10-01T14:00:00Z'},
                'end': {'dateTime': '2026-10-01T15:00:00Z'},
                'attendees': [{'emailAddress': {'name': 'Pat', 'address': 'pat@example.com'}}],
            }]})
        if path.endswith('/me/onlineMeetings'):
            assert request.url.params.get('$filter') == "JoinWebUrl eq 'https://teams.microsoft.com/l/meetup-join/abc'"
            return httpx.Response(200, json={'value': [{'id': 'meeting/id+='}]})
        if path.endswith('/transcripts'):
            assert 'meeting%2Fid%2B%3D' in str(request.url)
            return httpx.Response(200, json={'value': [{'id': 'transcript/id+='}]})
        if path.endswith('/content'):
            assert 'transcript%2Fid%2B%3D' in str(request.url)
            return httpx.Response(
                200,
                text='WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<v Pat>The launch moved.</v>\n',
                headers={'content-type': 'text/vtt'},
            )
        raise AssertionError(f'unexpected request: {request.method} {request.url}')

    monkeypatch.setattr('pmo_agents.calendar_sync.microsoft_client.httpx.Client', _client_factory(handler))
    items = MicrosoftCalendarClient().list_recent_transcripts(
        'token', datetime(2026, 9, 30, tzinfo=timezone.utc),
        now=datetime(2026, 10, 1, 16, tzinfo=timezone.utc),
    )
    assert len(items) == 1
    assert items[0].external_id == 'meeting/id+=:transcript/id+='
    assert items[0].title == 'Atlas steering'
    assert items[0].text == 'Pat: The launch moved.'
    assert items[0].attendees == [{'name': 'Pat', 'email': 'pat@example.com'}]


def test_transcript_reader_retries_only_speaker_attribution_policy_failure(monkeypatch):
    content_accepts = []

    def handler(request):
        path = request.url.path
        if path.endswith('/me/calendarView'):
            return httpx.Response(200, json={'value': [{
                'subject': 'Review', 'isOnlineMeeting': True,
                'onlineMeeting': {'joinUrl': 'https://teams.microsoft.com/l/join'},
                'start': {'dateTime': '2026-10-01T14:00:00Z'},
                'end': {'dateTime': '2026-10-01T15:00:00Z'},
            }]})
        if path.endswith('/me/onlineMeetings'):
            return httpx.Response(200, json={'value': [{'id': 'm'}]})
        if path.endswith('/transcripts'):
            return httpx.Response(200, json={'value': [{'id': 't'}]})
        if path.endswith('/content'):
            accept = request.headers.get('accept')
            content_accepts.append(accept)
            if accept == 'text/vtt':
                return httpx.Response(403, json={'error': {'innerError': {'code': 'SpeakerAttributionNotAllowed'}}})
            assert accept == 'application/vnd.microsoft.graph.transcript+text'
            return httpx.Response(
                200,
                text='WEBVTT\n\n00:00:01.000 --> 00:00:03.000\nThe launch moved.\n',
            )
        raise AssertionError(str(request.url))

    monkeypatch.setattr('pmo_agents.calendar_sync.microsoft_client.httpx.Client', _client_factory(handler))
    items = MicrosoftCalendarClient().list_recent_transcripts(
        'token', None, now=datetime(2026, 10, 1, 16, tzinfo=timezone.utc),
    )
    assert [x.text for x in items] == ['The launch moved.']
    assert content_accepts == ['text/vtt', 'application/vnd.microsoft.graph.transcript+text']


def test_transcript_reader_does_not_turn_arbitrary_403_into_unattributed_retry(monkeypatch):
    content_calls = 0

    def handler(request):
        nonlocal content_calls
        path = request.url.path
        if path.endswith('/me/calendarView'):
            return httpx.Response(200, json={'value': [{
                'subject': 'Review', 'isOnlineMeeting': True,
                'onlineMeeting': {'joinUrl': 'https://teams.microsoft.com/l/join'},
                'start': {'dateTime': '2026-10-01T14:00:00Z'},
                'end': {'dateTime': '2026-10-01T15:00:00Z'},
            }]})
        if path.endswith('/me/onlineMeetings'):
            return httpx.Response(200, json={'value': [{'id': 'm'}]})
        if path.endswith('/transcripts'):
            return httpx.Response(200, json={'value': [{'id': 't'}]})
        if path.endswith('/content'):
            content_calls += 1
            return httpx.Response(403, json={'error': {'innerError': {'code': 'Forbidden'}}})
        raise AssertionError(str(request.url))

    monkeypatch.setattr('pmo_agents.calendar_sync.microsoft_client.httpx.Client', _client_factory(handler))
    items = MicrosoftCalendarClient().list_recent_transcripts(
        'token', None, now=datetime(2026, 10, 1, 16, tzinfo=timezone.utc),
    )
    assert items == []
    assert content_calls == 1


def test_transcript_reader_follows_calendar_view_nextlink(monkeypatch):
    calendar_calls = []

    def handler(request):
        path = request.url.path
        if path.endswith('/me/calendarView'):
            calendar_calls.append(request)
            if len(calendar_calls) == 1:
                assert request.url.params.get('$top') == '50'
                assert request.url.params.get('startDateTime')
                return httpx.Response(200, json={
                    'value': [],
                    '@odata.nextLink': 'https://graph.microsoft.com/v1.0/me/calendarView?$skip=50&opaque=a%2Bb',
                })
            assert request.url.params.get('$skip') == '50'
            assert request.url.params.get('opaque') == 'a+b'
            assert 'startDateTime' not in request.url.params
            return httpx.Response(200, json={'value': [{
                'subject': 'Page two review', 'isOnlineMeeting': True,
                'onlineMeeting': {'joinUrl': 'https://teams.microsoft.com/l/page-two'},
                'start': {'dateTime': '2026-10-01T14:00:00Z'},
                'end': {'dateTime': '2026-10-01T15:00:00Z'},
            }]})
        if path.endswith('/me/onlineMeetings'):
            return httpx.Response(200, json={'value': [{'id': 'm2'}]})
        if path.endswith('/transcripts'):
            return httpx.Response(200, json={'value': [{'id': 't2'}]})
        if path.endswith('/content'):
            return httpx.Response(
                200,
                text='WEBVTT\n\n00:00:01.000 --> 00:00:03.000\n<v Pat>Found on page two.</v>\n',
            )
        raise AssertionError(str(request.url))

    monkeypatch.setattr('pmo_agents.calendar_sync.microsoft_client.httpx.Client', _client_factory(handler))
    items = MicrosoftCalendarClient().list_recent_transcripts(
        'token', None, now=datetime(2026, 10, 1, 16, tzinfo=timezone.utc),
    )
    assert [item.text for item in items] == ['Pat: Found on page two.']
    assert len(calendar_calls) == 2


def test_transcript_reader_rejects_foreign_calendar_nextlink_before_request(monkeypatch):
    foreign_called = False

    def handler(request):
        nonlocal foreign_called
        if request.url.host != 'graph.microsoft.com':
            foreign_called = True
            raise AssertionError('credentials followed a foreign calendar link')
        return httpx.Response(200, json={
            'value': [],
            '@odata.nextLink': 'https://evil.example/calendarView?token=secret',
        })

    monkeypatch.setattr('pmo_agents.calendar_sync.microsoft_client.httpx.Client', _client_factory(handler))
    with pytest.raises(ConnectorError, match='unsafe pagination link'):
        MicrosoftCalendarClient().list_recent_transcripts(
            'token', None, now=datetime(2026, 10, 1, 16, tzinfo=timezone.utc),
        )
    assert foreign_called is False


def test_transcript_reader_fails_closed_instead_of_truncating_after_page_cap(monkeypatch):
    pages = []

    def handler(request):
        if not request.url.path.endswith('/me/calendarView'):
            raise AssertionError(str(request.url))
        page = int(request.url.params.get('$skip', '0'))
        pages.append(page)
        return httpx.Response(200, json={
            'value': [],
            '@odata.nextLink': f'https://graph.microsoft.com/v1.0/me/calendarView?$skip={page + 50}',
        })

    monkeypatch.setattr('pmo_agents.calendar_sync.microsoft_client.httpx.Client', _client_factory(handler))
    with pytest.raises(CalendarAuthError, match='exceeded 3 pages'):
        MicrosoftCalendarClient().list_recent_transcripts(
            'token', None, now=datetime(2026, 10, 1, 16, tzinfo=timezone.utc),
        )
    assert pages == [0, 50, 100]


def test_transcript_batch_returns_guarded_checkpoint_and_resumes_page_four(monkeypatch):
    pages = []

    def handler(request):
        if not request.url.path.endswith('/me/calendarView'):
            raise AssertionError(str(request.url))
        page = int(request.url.params.get('$skip', '0'))
        pages.append(page)
        payload = {'value': []}
        if page < 150:
            payload['@odata.nextLink'] = (
                f'https://graph.microsoft.com/v1.0/me/calendarView?$skip={page + 50}&opaque=a%2Bb'
            )
        return httpx.Response(200, json=payload)

    monkeypatch.setattr('pmo_agents.calendar_sync.microsoft_client.httpx.Client', _client_factory(handler))
    client = MicrosoftCalendarClient()
    started = datetime(2026, 10, 1, 16, tzinfo=timezone.utc)

    first = client.list_recent_transcripts_batch('token', None, now=started, max_pages=3)
    assert first.transcripts == []
    assert first.checkpoint['kind'] == 'calendar_view'
    assert first.checkpoint['url'].endswith('$skip=150&opaque=a%2Bb')
    assert len(first.checkpoint['seen']) == 3

    second = client.list_recent_transcripts_batch(
        'token', None, first.checkpoint, now=started, max_pages=3,
    )
    assert second.transcripts == [] and second.checkpoint is None
    assert pages == [0, 50, 100, 150]


def test_transcript_batch_rejects_copied_or_looped_checkpoint_before_request(monkeypatch):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json={'value': []})

    monkeypatch.setattr('pmo_agents.calendar_sync.microsoft_client.httpx.Client', _client_factory(handler))
    client = MicrosoftCalendarClient()
    now = datetime(2026, 10, 1, 16, tzinfo=timezone.utc)

    with pytest.raises(ConnectorError, match='unsafe pagination link'):
        client.list_recent_transcripts_batch(
            'token', None,
            {'kind': 'calendar_view', 'url': 'https://evil.example/v1.0/me/calendarView?$skip=50', 'seen': []},
            now=now,
        )
    with pytest.raises(CalendarAuthError, match='repeated'):
        client.list_recent_transcripts_batch(
            'token', None,
            {'kind': 'calendar_view',
             'url': 'https://graph.microsoft.com/v1.0/me/calendarView?$skip=50',
             'seen': ['https://graph.microsoft.com/v1.0/me/calendarView?$skip=50']},
            now=now,
        )
    assert calls == []
