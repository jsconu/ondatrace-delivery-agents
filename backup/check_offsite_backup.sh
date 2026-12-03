#!/usr/bin/env bash
# End-to-end check of the offsite backup image, with no production access and no real storage.
#
#   CHECK_DATABASE_URL=postgresql://user:pass@host:5432/db  bash backup/check_offsite_backup.sh
#
# CHECK_DATABASE_URL must be a disposable database with the Ondatrace migrations applied, reachable
# from inside a container (CI uses --network host; on Docker Desktop use host.docker.internal).
# Optional: CHECK_DOCKER_NETWORK (e.g. host).
#
# It builds the image, then: plants an old backup and an unrelated file in a local "bucket"
# folder, runs the backup with a throwaway age key, and checks that the new backup decrypts with
# that key and restores the marker row, that the old backup was pruned and the unrelated file
# kept, and that a run against a database that cannot be dumped fails without uploading.
set -euo pipefail

: "${CHECK_DATABASE_URL:?set CHECK_DATABASE_URL to a disposable migrated database}"
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE=ondatrace-backup-check
NET=()
[ -n "${CHECK_DOCKER_NETWORK:-}" ] && NET=(--network "$CHECK_DOCKER_NETWORK")
WORK="$(mktemp -d)"
trap 'docker run --rm -v "$HOST_WORK:/w" alpine:3.20 rm -rf /w/bucket /w/keys /w/out >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT
mkdir -p "$WORK/bucket" "$WORK/keys" "$WORK/out"
chmod 0777 "$WORK/bucket" "$WORK/keys" "$WORK/out"
# mktemp -d is owner-only; the image runs as the postgres user, which must be able to enter it.
chmod 0711 "$WORK"
# Git Bash on Windows: hand Docker a Windows path and stop MSYS rewriting /bucket-style arguments.
HOST_WORK="$WORK"
if command -v cygpath >/dev/null 2>&1; then HOST_WORK="$(cygpath -m "$WORK")"; export MSYS_NO_PATHCONV=1; fi

fail() { echo "CHECK FAILED: $*" >&2; exit 1; }
in_image() { docker run --rm "${NET[@]}" --entrypoint sh -v "$HOST_WORK:/w" "$IMAGE" -c "$1"; }

echo "== building image"
HOST_ROOT="$ROOT"
command -v cygpath >/dev/null 2>&1 && HOST_ROOT="$(cygpath -m "$ROOT")"
docker build -q -f "$HOST_ROOT/backup/Dockerfile" -t "$IMAGE" "$HOST_ROOT" >/dev/null

echo "== preparing marker row, throwaway key and bucket contents"
MARKER="backup-check-$(date +%s)"
in_image "psql -X -v ON_ERROR_STOP=1 -q -d '$CHECK_DATABASE_URL' -c \"
    CREATE TABLE IF NOT EXISTS backup_check_marker (marker text PRIMARY KEY);
    INSERT INTO backup_check_marker VALUES ('$MARKER');\""
in_image "age-keygen -o /w/keys/key.txt 2>/dev/null && age-keygen -y /w/keys/key.txt > /w/keys/recipient.txt"
RECIPIENT="$(cat "$WORK/keys/recipient.txt")"
in_image "echo old > /w/bucket/ondatrace-20200101T000000Z.dump.age && touch -d '2020-01-01 00:00:00' /w/bucket/ondatrace-20200101T000000Z.dump.age \
       && echo keep > /w/bucket/unrelated.txt && touch -d '2020-01-01 00:00:00' /w/bucket/unrelated.txt"

echo "== running backup"
docker run --rm "${NET[@]}" -v "$HOST_WORK/bucket:/bucket" \
    -e DATABASE_URL="$CHECK_DATABASE_URL" -e BACKUP_AGE_RECIPIENT="$RECIPIENT" -e BACKUP_REMOTE=/bucket \
    "$IMAGE" | tee "$WORK/run.log"
grep -q "restore check passed" "$WORK/run.log" || fail "restore check did not run"
if grep -q "$CHECK_DATABASE_URL" "$WORK/run.log"; then fail "database URL appeared in the log"; fi

NEW="$(cd "$WORK/bucket" && ls ondatrace-*.dump.age | grep -v 20200101 || true)"
[ "$(echo "$NEW" | wc -w)" = 1 ] || fail "expected exactly one new backup, found: $NEW"
[ -f "$WORK/bucket/$NEW.json" ] || fail "manifest missing"
[ ! -e "$WORK/bucket/ondatrace-20200101T000000Z.dump.age" ] || fail "old backup was not pruned"
[ -f "$WORK/bucket/unrelated.txt" ] || fail "unrelated file was deleted"
if in_image "head -c 200 /w/bucket/$NEW | grep -aq PGDMP"; then fail "backup is not encrypted"; fi

echo "== decrypting with the private key and restoring into a fresh database"
in_image "set -e
    age -d -i /w/keys/key.txt -o /tmp/db.dump /w/bucket/$NEW
    initdb -D /tmp/pg -U drill --auth=trust -E UTF8 --locale=C >/dev/null
    pg_ctl -D /tmp/pg -o \"-c listen_addresses='' -k /tmp\" -w start >/dev/null
    createdb -h /tmp -U drill restored
    pg_restore --exit-on-error --no-owner --no-privileges -h /tmp -U drill -d restored /tmp/db.dump
    psql -X -At -h /tmp -U drill -d restored -c \"SELECT marker FROM backup_check_marker WHERE marker = '$MARKER'\" > /w/out/marker.txt
    pg_ctl -D /tmp/pg -m fast -w stop >/dev/null"
[ "$(cat "$WORK/out/marker.txt")" = "$MARKER" ] || fail "marker row missing from the restored copy"

echo "== a database that cannot be dumped must fail without uploading"
BEFORE="$(ls "$WORK/bucket" | wc -l)"
if docker run --rm "${NET[@]}" -v "$HOST_WORK/bucket:/bucket" \
    -e DATABASE_URL="postgresql://nobody:wrong@127.0.0.1:1/none" -e BACKUP_AGE_RECIPIENT="$RECIPIENT" -e BACKUP_REMOTE=/bucket \
    "$IMAGE" > "$WORK/fail.log" 2>&1; then fail "backup against a dead database reported success"; fi
grep -q "FAILED" "$WORK/fail.log" || fail "failure was not logged"
[ "$(ls "$WORK/bucket" | wc -l)" = "$BEFORE" ] || fail "a failed run changed the bucket"

in_image "psql -X -q -d '$CHECK_DATABASE_URL' -c 'DROP TABLE IF EXISTS backup_check_marker'"
echo "OFFSITE_BACKUP_CHECK_OK"
