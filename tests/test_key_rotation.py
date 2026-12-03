from cryptography.fernet import Fernet, InvalidToken
import pytest

from pmo_agents.config import settings
from pmo_agents.encryption import (
    EncryptionKeyMissingError, decrypt_credentials_dict, decrypt_text, encrypt_text, encryption_key_problem,
)
from pmo_agents.key_rotation import rotate
from psycopg.types.json import Jsonb

OLD = Fernet.generate_key().decode()
NEW = Fernet.generate_key().decode()


@pytest.fixture()
def probe(pg_conn):
    """A throwaway table (rolled back with the test) holding values sealed with the old key."""
    pg_conn.execute("CREATE TABLE key_rotation_probe (id int, secret text, creds jsonb, note text)")
    old = Fernet(OLD.encode())
    pg_conn.execute(
        "INSERT INTO key_rotation_probe VALUES (1, %s, %s, 'plain note'), (2, NULL, %s, NULL)",
        (old.encrypt(b"refresh-token").decode(),
         Jsonb({"__enc__": old.encrypt(b'{"bot_token": "xoxb-1"}').decode()}),
         Jsonb({"bot_token": "legacy-plaintext"})),
    )
    return pg_conn


def _row(conn, row_id):
    return conn.execute("SELECT * FROM key_rotation_probe WHERE id = %s", (row_id,)).fetchone()


def _probe_result(report):
    return {c.column: c for c in report.columns if c.table == "key_rotation_probe"}


def test_the_current_key_encrypts_and_previous_keys_still_decrypt(monkeypatch):
    monkeypatch.setattr(settings, "encryption_key", OLD)
    sealed_with_old = encrypt_text("token")
    monkeypatch.setattr(settings, "encryption_key", NEW)
    monkeypatch.setattr(settings, "encryption_key_previous", OLD)
    assert decrypt_text(sealed_with_old) == "token"
    Fernet(NEW.encode()).decrypt(encrypt_text("fresh").encode())  # new values use the new key only


def test_an_invalid_previous_key_is_reported(monkeypatch):
    monkeypatch.setattr(settings, "encryption_key_previous", "not-a-key")
    assert "ENCRYPTION_KEY_PREVIOUS" in encryption_key_problem()
    with pytest.raises(EncryptionKeyMissingError):
        encrypt_text("x")


def test_a_report_only_run_changes_nothing(probe):
    before = _row(probe, 1)
    report = rotate(probe, NEW, [OLD], apply=False)
    cols = _probe_result(report)
    assert cols["secret"].rotated == 1 and cols["creds"].rotated == 1
    assert _row(probe, 1) == before


def test_rotation_re_encrypts_text_and_json_values_and_leaves_plaintext(probe, monkeypatch):
    report = rotate(probe, NEW, [OLD], apply=True)
    cols = _probe_result(report)
    assert (cols["secret"].rotated, cols["creds"].rotated) == (1, 1)
    assert "note" not in cols

    monkeypatch.setattr(settings, "encryption_key", NEW)
    monkeypatch.setattr(settings, "encryption_key_previous", None)
    row = _row(probe, 1)
    assert decrypt_text(row["secret"]) == "refresh-token"
    assert decrypt_credentials_dict(row["creds"]) == {"bot_token": "xoxb-1"}
    assert row["note"] == "plain note"
    assert _row(probe, 2)["creds"] == {"bot_token": "legacy-plaintext"}
    with pytest.raises(InvalidToken):
        Fernet(OLD.encode()).decrypt(row["secret"].encode())

    again = _probe_result(rotate(probe, NEW, [OLD], apply=True))
    assert (again["secret"].rotated, again["secret"].already_current) == (0, 1)


def test_a_value_no_key_can_read_is_counted_and_left_alone(probe):
    stranger = Fernet(Fernet.generate_key()).encrypt(b"x").decode()
    probe.execute("UPDATE key_rotation_probe SET secret = %s WHERE id = 1", (stranger,))
    cols = _probe_result(rotate(probe, NEW, [OLD], apply=True))
    assert cols["secret"].unreadable == 1
    assert _row(probe, 1)["secret"] == stranger


def test_a_real_connector_saved_with_the_old_key_reads_with_only_the_new_key_after_rotation(pg_conn, org_id, monkeypatch):
    from pmo_agents.connectors.tools import create_org_connector, fetch_connector_row
    from tests.fixtures.portfolio_fixtures import seed_project
    project_id = seed_project(pg_conn, org_id, "P1")
    monkeypatch.setattr(settings, "encryption_key", OLD)
    connector_id = create_org_connector(pg_conn, org_id, project_id, "fake_comms", "comms", {},
                                        {"bot_token": "xoxb-real", "team_id": "T1"})
    rotate(pg_conn, NEW, [OLD], apply=True)
    monkeypatch.setattr(settings, "encryption_key", NEW)
    assert fetch_connector_row(pg_conn, org_id, connector_id)["credentials"]["bot_token"] == "xoxb-real"
