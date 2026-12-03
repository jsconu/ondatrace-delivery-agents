#!/bin/sh
# CI-only logical backup/restore on a disposable PostgreSQL 18 service.
# Refuses to run against any nonlocal database or a differently named account/database.
# This does NOT restore or validate Railway's native volume backups or PITR.
set -eu

if [ "${RESTORE_DRILL_SYNTHETIC_ONLY:-}" != "1" ] ||
   [ "${PGHOST:-}" != "127.0.0.1" ] ||
   [ "${PGPORT:-}" != "5432" ] ||
   [ "${PGUSER:-}" != "restore" ] ||
   [ "${PGDATABASE:-}" != "restore_source_ci" ]; then
  echo "Refusing restore drill: CI synthetic-only guard failed." >&2
  exit 2
fi

target="restore_target_ci"
# A target name preexisting on the local server is a stop condition; never overwrite it.
exists="$(psql -X -v ON_ERROR_STOP=1 -d postgres -Atc "SELECT count(*) FROM pg_database WHERE datname='$target'")"
if [ "$exists" != "0" ]; then
  echo "Refusing restore drill: target database already exists." >&2
  exit 2
fi

dump="$(mktemp /tmp/ondatrace-restore-XXXXXXXX)"
created=0
cleanup() {
  rm -f "$dump"
  if [ "$created" = "1" ]; then
    dropdb --if-exists "$target" >/dev/null || echo "Warning: cleanup failed for disposable target." >&2
  fi
}
trap cleanup 0
trap 'exit 130' 1 2 3 15

# The source must contain Ondatrace's applied schema before any further work.
migration_count="$(psql -X -v ON_ERROR_STOP=1 -d "$PGDATABASE" -Atc "SELECT count(*) FROM schema_migrations")"
if [ "$migration_count" -lt 100 ]; then
  echo "Refusing restore drill: source is not a migrated Ondatrace test database." >&2
  exit 2
fi

psql -X -v ON_ERROR_STOP=1 -d "$PGDATABASE" >/dev/null <<'SQL'
CREATE TABLE restore_drill_projects (
  code text PRIMARY KEY,
  label text NOT NULL
);
CREATE TABLE restore_drill_tasks (
  code text PRIMARY KEY,
  project_code text NOT NULL REFERENCES restore_drill_projects(code),
  title text NOT NULL,
  status text NOT NULL
);
INSERT INTO restore_drill_projects VALUES
  ('alpha', 'Synthetic Atlas'), ('beta', 'Synthetic Beacon');
INSERT INTO restore_drill_tasks VALUES
  ('a1', 'alpha', 'Synthetic milestone', 'planned'),
  ('b1', 'beta', 'Synthetic dependency', 'at-risk');
SQL

q="SELECT md5(string_agg(code || ':' || project_code || ':' || title || ':' || status, '|' ORDER BY code)) FROM restore_drill_tasks"
before="$(psql -X -v ON_ERROR_STOP=1 -d "$PGDATABASE" -Atc "$q")"
source_tables="$(psql -X -v ON_ERROR_STOP=1 -d "$PGDATABASE" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname='public'")"
started="$(date +%s)"
pg_dump --format=custom --no-owner --no-acl --file="$dump" "$PGDATABASE"

# Prove this is a prior-state restore, not merely reading back live source data.
psql -X -v ON_ERROR_STOP=1 -d "$PGDATABASE" >/dev/null -c "DELETE FROM restore_drill_tasks WHERE code='b1'"
after="$(psql -X -v ON_ERROR_STOP=1 -d "$PGDATABASE" -Atc "$q")"
if [ "$before" = "$after" ]; then
  echo "Source mutation did not change synthetic evidence; test invalid." >&2
  exit 1
fi

createdb "$target"
created=1
pg_restore --exit-on-error --no-owner --no-acl --dbname="$target" "$dump"

actual="$(psql -X -v ON_ERROR_STOP=1 -d "$target" -Atc "$q")"
target_tables="$(psql -X -v ON_ERROR_STOP=1 -d "$target" -Atc "SELECT count(*) FROM pg_tables WHERE schemaname='public'")"
target_migrations="$(psql -X -v ON_ERROR_STOP=1 -d "$target" -Atc "SELECT count(*) FROM schema_migrations")"
foreign_keys="$(psql -X -v ON_ERROR_STOP=1 -d "$target" -Atc "SELECT count(*) FROM pg_constraint WHERE conrelid='restore_drill_tasks'::regclass AND contype='f'")"
restored_rows="$(psql -X -v ON_ERROR_STOP=1 -d "$target" -Atc "SELECT count(*) FROM restore_drill_tasks")"
if [ "$before" != "$actual" ] ||
   [ "$source_tables" != "$target_tables" ] ||
   [ "$migration_count" != "$target_migrations" ] ||
   [ "$foreign_keys" != "1" ] ||
   [ "$restored_rows" != "2" ]; then
  echo "Restore validation failed (data, schema, migrations, FK or rows)." >&2
  exit 1
fi

elapsed="$(($(date +%s) - started))"
echo "PASS: Synthetic PostgreSQL 18 logical backup/restore validated in ${elapsed}s."
echo "Validated: ${target_tables} schema tables, ${target_migrations} migrations, 2 pre-change task rows and FK."
echo "Scope: ephemeral CI database only. Not a Railway native snapshot restore, production restore or RTO/RPO measurement."
