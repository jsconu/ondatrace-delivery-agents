import pytest

from pmo_agents.docs_export.base import DocSection
from pmo_agents.docs_export.errors import DocsAuthError
from pmo_agents.docs_export.tools import (
    create_connection,
    delete_connection,
    export_document,
    fetch_connection,
    fetch_connections_for_user,
    get_valid_access_token,
)
from tests.fixtures.docs_export_fixtures import FakeDocsClient
from tests.fixtures.gamification_fixtures import seed_user


def _token_data(expires_in=3600, refresh_token="refresh-1"):
    return {"access_token": "access-1", "refresh_token": refresh_token, "expires_in": expires_in}


def test_create_connection_inserts_and_returns_id(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")

    row = fetch_connection(pg_conn, user_id, connection_id)
    assert row["provider"] == "google"
    assert row["access_token"] == "access-1"
    assert row["refresh_token"] == "refresh-1"
    assert row["provider_account_email"] == "user@gmail.com"
    assert row["token_expires_at"] is not None


def test_create_connection_upserts_on_repeat_connect(pg_conn):
    user_id = seed_user(pg_conn)
    first_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    second_id = create_connection(
        pg_conn, user_id, "google", _token_data(refresh_token="refresh-2"), "user@gmail.com"
    )
    assert first_id == second_id

    connections = fetch_connections_for_user(pg_conn, user_id)
    assert len(connections) == 1
    assert connections[0]["refresh_token"] == "refresh-2"


def test_create_connection_same_user_can_connect_both_providers(pg_conn):
    user_id = seed_user(pg_conn)
    create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    create_connection(pg_conn, user_id, "microsoft", _token_data(), "user@outlook.com")

    connections = fetch_connections_for_user(pg_conn, user_id)
    assert {c["provider"] for c in connections} == {"google", "microsoft"}


def test_delete_connection(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    assert delete_connection(pg_conn, user_id, connection_id) is True
    assert fetch_connection(pg_conn, user_id, connection_id) is None


def test_get_valid_access_token_returns_stored_token_when_not_expired(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeDocsClient()

    token = get_valid_access_token(pg_conn, connection, fake_client)
    assert token == "access-1"
    assert fake_client.refresh_calls == []


def test_get_valid_access_token_refreshes_when_expired(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(expires_in=-10), "user@gmail.com")
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeDocsClient()

    token = get_valid_access_token(pg_conn, connection, fake_client)
    assert token == "fake-refreshed-token"
    assert fake_client.refresh_calls == ["refresh-1"]

    row = fetch_connection(pg_conn, user_id, connection_id)
    assert row["access_token"] == "fake-refreshed-token"


def test_get_valid_access_token_raises_docs_auth_error_when_refresh_fails(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(expires_in=-10), "user@gmail.com")
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeDocsClient(should_fail_refresh=True)

    with pytest.raises(DocsAuthError):
        get_valid_access_token(pg_conn, connection, fake_client)


def test_get_valid_access_token_raises_when_no_refresh_token_on_file(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(
        pg_conn, user_id, "google", {"access_token": "access-1", "expires_in": -10}, "user@gmail.com",
    )
    connection = fetch_connection(pg_conn, user_id, connection_id)
    fake_client = FakeDocsClient()

    with pytest.raises(DocsAuthError):
        get_valid_access_token(pg_conn, connection, fake_client)


def test_export_document_first_call_creates_and_tracks(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    fake_client = FakeDocsClient()

    result = export_document(
        pg_conn, user_id, connection_id, fake_client, "portfolio", "org-1", "Portfolio Report",
        [DocSection(heading="Health", bullets=["on_track: 1"])],
    )
    assert result["created"] is True
    assert result["external_url"] == "https://docs.example/doc/file_1"
    assert len(fake_client.created_documents) == 1
    # The footer section is appended by export_document itself.
    assert fake_client.created_documents[0]["sections"][-1].paragraphs[0].startswith("Generated ")

    count = pg_conn.execute("SELECT count(*) AS n FROM doc_exports").fetchone()["n"]
    assert count == 1


def test_export_document_second_call_updates_in_place_not_a_duplicate(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    fake_client = FakeDocsClient()

    export_document(pg_conn, user_id, connection_id, fake_client, "portfolio", "org-1", "Portfolio Report", [])
    result = export_document(pg_conn, user_id, connection_id, fake_client, "portfolio", "org-1", "Portfolio Report", [])

    assert result["created"] is False
    assert len(fake_client.created_documents) == 1  # still just the first one
    assert len(fake_client.updated_documents) == 1

    count = pg_conn.execute("SELECT count(*) AS n FROM doc_exports").fetchone()["n"]
    assert count == 1  # no duplicate row


def test_export_document_falls_back_to_create_when_doc_was_deleted_externally(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")

    export_document(pg_conn, user_id, connection_id, FakeDocsClient(), "portfolio", "org-1", "Portfolio Report", [])

    failing_client = FakeDocsClient(should_fail_update=True)
    result = export_document(pg_conn, user_id, connection_id, failing_client, "portfolio", "org-1", "Portfolio Report", [])

    assert result["created"] is True  # the fallback create, not an update
    assert len(failing_client.created_documents) == 1

    row = pg_conn.execute("SELECT external_file_id FROM doc_exports").fetchone()
    assert row["external_file_id"] == failing_client.created_documents[0]["id"]


def test_export_document_different_source_ids_produce_independent_tracking_rows(pg_conn):
    user_id = seed_user(pg_conn)
    connection_id = create_connection(pg_conn, user_id, "google", _token_data(), "user@gmail.com")
    fake_client = FakeDocsClient()

    export_document(pg_conn, user_id, connection_id, fake_client, "project_status", "project-1", "Project 1 Status", [])
    export_document(pg_conn, user_id, connection_id, fake_client, "project_status", "project-2", "Project 2 Status", [])

    count = pg_conn.execute("SELECT count(*) AS n FROM doc_exports").fetchone()["n"]
    assert count == 2
    assert len(fake_client.created_documents) == 2
