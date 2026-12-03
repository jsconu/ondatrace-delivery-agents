"""The Railway pre-deploy step: MIGRATIONS_MODE=check refuses a deploy while migrations are pending,
listing them and applying nothing; the default still applies them."""

import shutil

import pytest

import db.apply_migrations as migrations
from pmo_agents.config import settings
from scripts import railway_predeploy


@pytest.fixture()
def migrations_dir(tmp_path, monkeypatch):
    """A copy of the real migrations folder (all already applied to the test database), so a test can
    add a pretend new one without touching the repo."""
    for path in migrations.MIGRATIONS_DIR.glob("*.sql"):
        shutil.copy(path, tmp_path / path.name)
    monkeypatch.setattr(migrations, "MIGRATIONS_DIR", tmp_path)
    monkeypatch.setenv("DATABASE_URL", settings.test_database_url)
    monkeypatch.setenv("SERVICE_ROLE", "web")
    return tmp_path


def test_nothing_is_pending_on_a_fully_migrated_database(migrations_dir):
    assert migrations.pending_migrations(settings.test_database_url) == []


def test_check_mode_passes_when_nothing_is_pending(migrations_dir, monkeypatch, capsys):
    monkeypatch.setenv("MIGRATIONS_MODE", "check")
    assert railway_predeploy.main() == 0
    assert "current" in capsys.readouterr().out


def test_check_mode_fails_the_deploy_listing_what_is_pending_and_applies_nothing(migrations_dir, monkeypatch, capsys):
    (migrations_dir / "999_pretend_new.sql").write_text("CREATE TABLE should_never_exist (id int);")
    monkeypatch.setenv("MIGRATIONS_MODE", "check")

    assert railway_predeploy.main() == 1

    out = capsys.readouterr().out
    assert "999_pretend_new.sql" in out and "none were applied" in out
    assert migrations.pending_migrations(settings.test_database_url) == ["999_pretend_new.sql"]


def test_an_unknown_mode_fails_rather_than_guessing(migrations_dir, monkeypatch):
    monkeypatch.setenv("MIGRATIONS_MODE", "sometimes")
    assert railway_predeploy.main() == 1


def test_without_a_database_url_it_fails(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    assert railway_predeploy.main() == 1


@pytest.mark.parametrize("mode", ["apply", "check", "sometimes"])
def test_worker_blocks_pending_schema_without_applying_even_with_shared_apply_mode(
    migrations_dir, monkeypatch, capsys, mode,
):
    (migrations_dir / "999_worker_pending.sql").write_text("CREATE TABLE worker_must_not_create (id int);")
    monkeypatch.setenv("SERVICE_ROLE", "worker")
    monkeypatch.setenv("MIGRATIONS_MODE", mode)
    monkeypatch.setattr(railway_predeploy, "apply_production_migrations", lambda: pytest.fail("worker attempted migration"))

    assert railway_predeploy.main() == 1
    assert migrations.pending_migrations(settings.test_database_url) == ["999_worker_pending.sql"]
    assert "Worker deployment blocked" in capsys.readouterr().out


def test_worker_can_deploy_once_web_migrations_are_current(migrations_dir, monkeypatch):
    monkeypatch.setenv("SERVICE_ROLE", "worker")
    monkeypatch.setenv("MIGRATIONS_MODE", "apply")
    monkeypatch.setattr(railway_predeploy, "apply_production_migrations", lambda: pytest.fail("worker attempted migration"))
    assert railway_predeploy.main() == 0


def test_web_keeps_default_apply_behavior(migrations_dir, monkeypatch):
    monkeypatch.delenv("MIGRATIONS_MODE", raising=False)
    called = []
    monkeypatch.setattr(railway_predeploy, "apply_production_migrations", lambda: called.append(True))
    assert railway_predeploy.main() == 0
    assert called == [True]
