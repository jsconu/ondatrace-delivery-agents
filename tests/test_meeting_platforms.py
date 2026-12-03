"""Automatic Zoom, Webex and Google Meet transcripts (pmo_agents/meeting_platforms): the adapters read
the providers' documented shapes, never send a token off the provider's own hosts, and the pull stages
each transcript once, as a personal source of the person who connected it."""

import json
from datetime import datetime, timezone

import httpx
import pytest

from pmo_agents.config import settings
from pmo_agents.meeting_platforms import tools
from pmo_agents.meeting_platforms.base import MeetingTranscript, TranscriptBatch, on_host
from pmo_agents.meeting_platforms.google_meet import GoogleMeetClient
from pmo_agents.meeting_platforms.webex import WebexClient
from pmo_agents.meeting_platforms.zoom import ZoomClient

NOW = datetime(2026, 10, 12, 15, 0, tzinfo=timezone.utc)
VTT = "WEBVTT\n\n00:00:01.000 --> 00:00:04.000\nDana: The vendor slips two weeks.\n"


def _transport(routes: dict, seen: list):
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        for (host, path), response in routes.items():
            if request.url.host == host and request.url.path == path:
                return response(request) if callable(response) else response
        return httpx.Response(404)
    return httpx.MockTransport(handler)


def test_tokens_only_go_to_the_providers_own_hosts():
    assert on_host("https://us06web.zoom.us/rec/download/x", "zoom.us")
    assert not on_host("https://zoom.us.evil.com/x", "zoom.us")
    assert not on_host("http://zoom.us/x", "zoom.us")
    assert not on_host("https://user@zoom.us/x", "zoom.us")


def test_zoom_reads_transcript_files_and_skips_foreign_links():
    seen = []
    page = {"next_page_token": "p2", "meetings": [{
        "uuid": "m1", "topic": "Portal 2.0 steering", "start_time": "2026-10-10T14:00:00Z",
        "recording_files": [
            {"id": "f1", "file_type": "TRANSCRIPT", "status": "completed", "download_url": "https://zoom.us/rec/f1"},
            {"id": "f2", "file_type": "TRANSCRIPT", "status": "completed", "download_url": "https://evil.example/f2"},
            {"id": "f3", "file_type": "MP4", "download_url": "https://zoom.us/rec/f3"},
        ]}]}
    client = ZoomClient(transport=_transport({
        ("api.zoom.us", "/v2/users/me/recordings"): httpx.Response(200, json=page),
        ("zoom.us", "/rec/f1"): httpx.Response(200, text=VTT),
    }, seen))
    batch = client.list_transcripts_batch("tok", None, now=NOW)
    assert [t.external_id for t in batch.transcripts] == ["m1:f1"]
    assert batch.transcripts[0].title == "Portal 2.0 steering" and "vendor slips" in batch.transcripts[0].text
    assert batch.checkpoint["next_page_token"] == "p2" and batch.checkpoint["from"] == "2026-09-28"
    assert all(r.url.host != "evil.example" for r in seen)


def test_webex_follows_next_links_and_downloads_vtt():
    seen = []
    listing = httpx.Response(200, json={"items": [
        {"id": "t1", "meetingTopic": "Billing sync", "startTime": "2026-10-11T09:00:00Z", "status": "available",
         "vttDownloadLink": "https://webexapis.com/v1/meetingTranscripts/t1/download?format=vtt"},
        {"id": "t2", "status": "available", "vttDownloadLink": "https://elsewhere.example/t2"},
    ]}, headers={"link": '<https://webexapis.com/v1/meetingTranscripts?cursor=abc>; rel="next"'})
    client = WebexClient(transport=_transport({
        ("webexapis.com", "/v1/meetingTranscripts"): listing,
        ("webexapis.com", "/v1/meetingTranscripts/t1/download"): httpx.Response(200, text=VTT),
    }, seen))
    batch = client.list_transcripts_batch("tok", None, now=NOW)
    assert [t.external_id for t in batch.transcripts] == ["t1"] and batch.transcripts[0].title == "Billing sync"
    assert batch.checkpoint == {"next": "https://webexapis.com/v1/meetingTranscripts?cursor=abc"}
    assert all(r.url.host != "elsewhere.example" for r in seen)


def test_webex_asks_for_times_in_the_format_it_accepts():
    seen = []
    client = WebexClient(transport=_transport({
        ("webexapis.com", "/v1/meetingTranscripts"): httpx.Response(200, json={"items": []}),
    }, seen))
    client.list_transcripts_batch("tok", None, now=datetime(2026, 10, 26, 13, 50, 28, 499838, tzinfo=timezone.utc))
    params = seen[0].url.params
    assert params["to"] == "2026-10-26T13:50:28Z"  # no microseconds or "+00:00": Webex answers 400 to those
    assert params["from"].endswith("Z") and "." not in params["from"]


def test_google_meet_joins_entries_with_speaker_names():
    record = "conferenceRecords/r1"
    client = GoogleMeetClient(transport=_transport({
        ("meet.googleapis.com", "/v2/conferenceRecords"): httpx.Response(200, json={"conferenceRecords": [
            {"name": record, "startTime": "2026-10-11T16:00:00Z", "endTime": "2026-10-11T16:30:00Z"},
            {"name": "conferenceRecords/live", "startTime": "2026-10-12T14:50:00Z"}]}),
        ("meet.googleapis.com", f"/v2/{record}/transcripts"): httpx.Response(200, json={"transcripts": [
            {"name": f"{record}/transcripts/t1", "state": "FILE_GENERATED"}]}),
        ("meet.googleapis.com", f"/v2/{record}/participants"): httpx.Response(200, json={"participants": [
            {"name": f"{record}/participants/p1", "signedinUser": {"displayName": "Dana Lee"}}]}),
        ("meet.googleapis.com", f"/v2/{record}/transcripts/t1/entries"): httpx.Response(200, json={"transcriptEntries": [
            {"participant": f"{record}/participants/p1", "text": "The vendor slips."},
            {"participant": f"{record}/participants/p1", "text": "Two weeks."}]}),
    }, []))
    batch = client.list_transcripts_batch("tok", None, now=NOW)
    (t,) = batch.transcripts
    assert t.text == "Dana Lee: The vendor slips. Two weeks." and t.attendees == [{"name": "Dana Lee"}]
    assert t.external_id == f"{record}/transcripts/t1" and batch.checkpoint is None


class FakePlatform:
    configured = True

    def __init__(self, batches):
        self.batches, self.calls = list(batches), []

    def refresh_access_token(self, refresh_token):
        return {"access_token": "fresh", "refresh_token": "rotated", "expires_in": 3600}

    def list_transcripts_batch(self, access_token, checkpoint, *, now):
        self.calls.append((access_token, checkpoint))
        return self.batches.pop(0)


def _connect(pg_conn, org_id, user_id, provider="zoom", email="dana@acme.com"):
    cid = tools.create_connection(pg_conn, user_id, provider, {"access_token": "a", "refresh_token": "r",
                                                               "expires_in": -10}, email)
    tools.enable_sync(pg_conn, org_id, user_id, cid)
    return cid


def test_a_pull_stages_each_transcript_once_as_the_connecting_persons_own(pg_conn, org_id, member_id):
    pg_conn.execute("UPDATE orgs SET meeting_analysis_enabled = true WHERE id = %s", (org_id,))
    cid = _connect(pg_conn, org_id, member_id)
    meeting = MeetingTranscript("m1:f1", "Portal 2.0 steering", NOW, "Dana: The vendor slips.", [])
    client = FakePlatform([TranscriptBatch([meeting], {"next_page_token": "p2"}), TranscriptBatch([meeting], None)])

    first = tools.pull_transcripts(pg_conn, org_id, member_id, cid, client, now=NOW)
    assert first == {"pulled": 1, "skipped_duplicate": 0, "sync_complete": False}
    assert client.calls[0][0] == "fresh"   # the expired token was refreshed first
    state = pg_conn.execute("SELECT checkpoint FROM meeting_platform_sync_states WHERE connection_id = %s",
                            (cid,)).fetchone()
    # Paging state is encrypted: the stored text isn't the JSON, and decrypts back to it.
    from pmo_agents.encryption import decrypt_text
    assert "next_page_token" not in state["checkpoint"]
    assert json.loads(decrypt_text(state["checkpoint"]))["provider"] == {"next_page_token": "p2"}
    second = tools.pull_transcripts(pg_conn, org_id, member_id, cid, client, require_pending=True)
    assert second == {"pulled": 0, "skipped_duplicate": 1, "sync_complete": True}
    assert client.calls[1][1] == {"next_page_token": "p2"}
    row = pg_conn.execute("SELECT source, owner_user_id FROM meeting_records WHERE org_id = %s", (org_id,)).fetchone()
    assert row["source"] == "zoom" and str(row["owner_user_id"]) == member_id
    stored = pg_conn.execute("SELECT access_token, refresh_token FROM meeting_platform_connections WHERE id = %s",
                             (cid,)).fetchone()
    # Stored encrypted, and the rotated refresh token replaced the old one.
    from pmo_agents.encryption import decrypt_text
    assert stored["access_token"] != "fresh" and decrypt_text(stored["access_token"]) == "fresh"
    assert stored["refresh_token"] != "rotated" and decrypt_text(stored["refresh_token"]) == "rotated"


def test_nothing_is_read_while_meeting_transcripts_are_off(pg_conn, org_id, member_id):
    cid = _connect(pg_conn, org_id, member_id)
    client = FakePlatform([])
    assert tools.pull_transcripts(pg_conn, org_id, member_id, cid, client, now=NOW)["skipped"] == "meeting_analysis_disabled"
    assert client.calls == []


def test_a_connection_is_only_used_where_its_owner_belongs(pg_conn, org_id, member_id):
    other = str(pg_conn.execute("INSERT INTO orgs (name) VALUES ('Elsewhere') RETURNING id").fetchone()["id"])
    cid = tools.create_connection(pg_conn, member_id, "webex", {"access_token": "a"}, "dana@acme.com")
    with pytest.raises(ValueError):
        tools.enable_sync(pg_conn, other, member_id, cid)
