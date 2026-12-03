import json

from pmo_agents import slack_sources
from pmo_agents.connectors.tools import create_org_connector, fetch_connector_row


def seed(pg_conn, org_id, channel="C1", name="chosen", team="T1"):
    return create_org_connector(pg_conn, org_id, None, "slack_signal", "signal",
        config={"channel_id": channel, "channel_name": name},
        credentials={"bot_token": "fake", "team_id": team, "team_name": "Workspace"}, enabled=True)


def remember(pg_conn, org_id, connector_id, channels):
    slack_sources.record_channels(pg_conn, org_id, fetch_connector_row(pg_conn, org_id, connector_id), channels)


def test_sources_groups_channels_and_details_keep_management(client, pg_conn, org_id):
    seed(pg_conn, org_id)
    seed(pg_conn, org_id, "C2", "other")
    page = client.get(f"/orgs/{org_id}/sources").text
    assert page.count('aria-label="Slack source"') == 1
    assert "Manage channels" in page and "Remove #chosen" not in page and "Remove #other" not in page
    detail = client.get(f"/orgs/{org_id}/sources/slack").text
    assert "Remove #chosen" in detail and "Remove #other" in detail


def test_dismissal_survives_rename_but_new_channel_returns_notice(client, pg_conn, org_id):
    cid = seed(pg_conn, org_id)
    remember(pg_conn, org_id, cid, [{"id": "C1", "name": "chosen"}, {"id": "C2", "name": "social"}])
    url = f"/orgs/{org_id}/sources"
    assert "You have unconnected Slack channels" in client.get(url).text
    response = client.post(url + "/slack/acknowledge", data={"channel_keys": json.dumps(["T1", "C2"]), "back": "today"}, follow_redirects=False)
    assert response.headers["location"] == f"/orgs/{org_id}/today"
    remember(pg_conn, org_id, cid, [{"id": "C1", "name": "chosen"}, {"id": "C2", "name": "renamed"}])
    assert "You have unconnected Slack channels" not in client.get(url).text
    # Same count, a different ID: a count-based dismissal would miss this.
    remember(pg_conn, org_id, cid, [{"id": "C1", "name": "chosen"}, {"id": "C3", "name": "new"}])
    assert "You have unconnected Slack channels" in client.get(url).text


def test_acknowledging_old_page_does_not_hide_concurrently_discovered_channel(client, pg_conn, org_id):
    cid = seed(pg_conn, org_id)
    remember(pg_conn, org_id, cid, [{"id": "C2", "name": "old"}, {"id": "C3", "name": "new"}])
    client.post(f"/orgs/{org_id}/sources/slack/acknowledge", data={"channel_keys": json.dumps(["T1", "C2"])})
    assert "You have unconnected Slack channels" in client.get(f"/orgs/{org_id}/sources").text


def test_discovery_resurfaces_notice_and_keeps_review_after_provider_failure(client, pg_conn, org_id, fake_slack_client, monkeypatch):
    seed(pg_conn, org_id)
    fake_slack_client.scripted_channels = [{"id": "C1", "name": "chosen"}, {"id": "C2", "name": "old"}]
    slack_sources.refresh(pg_conn, org_id, fake_slack_client)
    slack_sources.acknowledge(pg_conn, org_id, [json.dumps(["T1", "C2"])])
    assert "You have unconnected Slack channels" not in client.get(f"/orgs/{org_id}/sources").text
    fake_slack_client.scripted_channels.append({"id": "C3", "name": "new"})
    slack_sources.refresh(pg_conn, org_id, fake_slack_client)
    def refuse(*args, **kwargs):
        raise RuntimeError("provider unavailable")
    monkeypatch.setattr(fake_slack_client, "list_channels", refuse)
    assert slack_sources.refresh(pg_conn, org_id, fake_slack_client)["errors"]
    assert "You have unconnected Slack channels" in client.get(f"/orgs/{org_id}/sources").text


def test_channel_review_is_owner_only_and_scoped_to_organization(client, member_client, pg_conn, org_id):
    cid = seed(pg_conn, org_id)
    remember(pg_conn, org_id, cid, [{"id": "C2", "name": "social"}])
    other_org = str(pg_conn.execute("INSERT INTO orgs(name) VALUES ('Other') RETURNING id").fetchone()["id"])
    other = seed(pg_conn, other_org)
    remember(pg_conn, other_org, other, [{"id": "C2", "name": "social"}])
    endpoint = f"/orgs/{org_id}/sources/slack"
    assert member_client.get(endpoint).status_code == 403
    assert member_client.post(endpoint + "/acknowledge").status_code == 403
    slack_sources.acknowledge(pg_conn, org_id, [json.dumps(["T1", "C2"])])
    assert pg_conn.execute("SELECT acknowledged_ids FROM slack_channel_reviews WHERE org_id = %s", (other_org,)).fetchone()["acknowledged_ids"] == []


def test_connected_channel_without_bot_membership_is_reviewable(client, pg_conn, org_id):
    cid = seed(pg_conn, org_id)
    remember(pg_conn, org_id, cid, [{"id": "C1", "name": "chosen", "is_member": False}])
    assert "You have unconnected Slack channels" in client.get(f"/orgs/{org_id}/sources").text
    slack_sources.acknowledge(pg_conn, org_id, [json.dumps(["T1", "C1"])])
    assert "You have unconnected Slack channels" not in client.get(f"/orgs/{org_id}/sources").text


def test_private_names_are_only_on_owner_channel_page(client, member_client, pg_conn, org_id):
    seed(pg_conn, org_id, "G1", "secret-launch")
    assert "secret-launch" not in member_client.get(f"/orgs/{org_id}/sources").text


def test_meeting_tile_reflects_teams_transcript_connection(client, pg_conn, org_id, test_user):
    from pmo_agents.calendar_sync.tools import create_connection, enable_transcript_sync
    cid = create_connection(pg_conn, test_user["id"], "microsoft", {"access_token": "fake"}, "me@example.com", transcripts_enabled=True)
    enable_transcript_sync(pg_conn, org_id, test_user["id"], cid)
    page = client.get(f"/orgs/{org_id}/sources").text
    tile = page.split("<b>Meeting transcripts</b>")[1].split("</article>")[0]
    assert "Microsoft Teams" in tile and "Connected</span>" in tile and "Manage connections" in tile


def test_meeting_tile_does_not_count_someone_elses_connection(client, member_client, pg_conn, org_id, test_user):
    from pmo_agents.meeting_platforms.tools import create_connection, enable_sync
    cid = create_connection(pg_conn, test_user["id"], "zoom", {"access_token": "fake"}, "me@example.com")
    enable_sync(pg_conn, org_id, test_user["id"], cid)
    tile = member_client.get(f"/orgs/{org_id}/sources").text.split("<b>Meeting transcripts</b>")[1].split("</article>")[0]
    assert "Connected</span>" not in tile


def test_meeting_tile_does_not_count_connection_enabled_only_for_another_org(client, pg_conn, org_id, test_user):
    from pmo_agents.meeting_platforms.tools import create_connection, enable_sync
    other_org = str(pg_conn.execute("INSERT INTO orgs(name) VALUES ('Other') RETURNING id").fetchone()["id"])
    pg_conn.execute("INSERT INTO user_orgs(user_id, org_id) VALUES (%s,%s)", (test_user["id"], other_org))
    cid = create_connection(pg_conn, test_user["id"], "zoom", {"access_token": "fake"}, "me@example.com")
    enable_sync(pg_conn, other_org, test_user["id"], cid)
    tile = client.get(f"/orgs/{org_id}/sources").text.split("<b>Meeting transcripts</b>")[1].split("</article>")[0]
    assert "Connected</span>" not in tile


def test_discovery_reads_new_channels_beyond_the_first_page(monkeypatch):
    import httpx
    from pmo_agents.connectors import slack_client
    real_client = httpx.Client
    seen = []
    def handle(request):
        cursor = request.url.params.get("cursor")
        seen.append(cursor)
        if not cursor:
            return httpx.Response(200, json={"ok": True, "channels": [], "response_metadata": {"next_cursor": "page-2"}})
        return httpx.Response(200, json={"ok": True, "channels": [{"id": "C_NEW", "name": "new", "is_member": False}], "response_metadata": {"next_cursor": ""}})
    monkeypatch.setattr(slack_client.httpx, "Client", lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs))
    channels = slack_client.RealSlackClient().list_channels("fake", include_private=True)
    assert seen == [None, "page-2"]
    assert channels[0]["id"] == "C_NEW" and channels[0]["is_member"] is False
