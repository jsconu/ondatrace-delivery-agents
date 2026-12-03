#!/bin/sh
# Nightly offsite backup of the Ondatrace production database (issue #66).
#
# Runs as its own Railway cron service inside the project's private network, because production
# Postgres has no public address. Each run:
#
#   1. takes a pg_dump (custom format) of DATABASE_URL
#   2. restores that dump into a throwaway Postgres inside this container and checks it against
#      the source (same tables, same applied migrations). A dump that does not restore is never
#      uploaded, and the run fails loudly.
#   3. encrypts it to an age PUBLIC key. The matching private key lives offline with the owner,
#      so neither this service nor the storage provider can read the backups.
#   4. uploads it to S3-compatible storage outside Railway, then deletes copies older than
#      BACKUP_RETENTION_DAYS
#   5. pings BACKUP_HEARTBEAT_URL (optional), so a missed or failed night raises an alert
#
# Required: DATABASE_URL, BACKUP_AGE_RECIPIENT, and either BACKUP_REMOTE (any rclone destination,
# used by the local and CI checks) or the BACKUP_S3_* settings below.
#   BACKUP_S3_ENDPOINT          e.g. https://<account>.r2.cloudflarestorage.com
#   BACKUP_S3_ACCESS_KEY_ID     a key scoped to this one bucket, write + list + delete only
#   BACKUP_S3_SECRET_ACCESS_KEY
#   BACKUP_S3_BUCKET
#   BACKUP_S3_PROVIDER          rclone provider name (Cloudflare, Backblaze, AWS, Other). Default Other
#   BACKUP_S3_REGION            default auto
#   BACKUP_PREFIX               folder inside the bucket. Default ondatrace
# Optional: BACKUP_RETENTION_DAYS (default 35), BACKUP_HEARTBEAT_URL (healthchecks.io style:
# GET <url> on success, GET <url>/fail on failure).
#
# Nothing secret is printed: not the database URL, not storage keys, not database contents.

set -eu

log() { printf '%s offsite-backup: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$*"; }

heartbeat() {
    [ -n "${BACKUP_HEARTBEAT_URL:-}" ] || return 0
    curl -fsS -m 15 --retry 3 -o /dev/null "${BACKUP_HEARTBEAT_URL}$1" || log "heartbeat ping failed"
}

WORK=""
SCRATCH_UP=0
finish() {
    status=$?
    if [ "$SCRATCH_UP" = 1 ]; then pg_ctl -D "$WORK/pg" -m immediate -w stop >/dev/null 2>&1 || true; fi
    [ -n "$WORK" ] && rm -rf "$WORK"
    if [ "$status" -ne 0 ]; then
        log "FAILED (exit $status); nothing new was kept offsite"
        heartbeat /fail
    fi
    exit "$status"
}
trap finish EXIT
trap 'exit 130' INT TERM

: "${DATABASE_URL:?DATABASE_URL is required}"
: "${BACKUP_AGE_RECIPIENT:?BACKUP_AGE_RECIPIENT (an age public key, age1...) is required}"
case "$BACKUP_AGE_RECIPIENT" in age1*) ;; *) echo "BACKUP_AGE_RECIPIENT must be an age public key (age1...)" >&2; exit 2 ;; esac
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-35}"
case "$RETENTION_DAYS" in ''|*[!0-9]*) echo "BACKUP_RETENTION_DAYS must be a whole number" >&2; exit 2 ;; esac
[ "$RETENTION_DAYS" -ge 7 ] || { echo "BACKUP_RETENTION_DAYS below 7 is refused" >&2; exit 2; }

if [ -n "${BACKUP_REMOTE:-}" ]; then
    REMOTE="$BACKUP_REMOTE"
else
    : "${BACKUP_S3_ENDPOINT:?set BACKUP_REMOTE or the BACKUP_S3_* settings}"
    : "${BACKUP_S3_ACCESS_KEY_ID:?BACKUP_S3_ACCESS_KEY_ID is required}"
    : "${BACKUP_S3_SECRET_ACCESS_KEY:?BACKUP_S3_SECRET_ACCESS_KEY is required}"
    : "${BACKUP_S3_BUCKET:?BACKUP_S3_BUCKET is required}"
    export RCLONE_CONFIG_OFFSITE_TYPE=s3
    export RCLONE_CONFIG_OFFSITE_PROVIDER="${BACKUP_S3_PROVIDER:-Other}"
    export RCLONE_CONFIG_OFFSITE_ENDPOINT="$BACKUP_S3_ENDPOINT"
    export RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID="$BACKUP_S3_ACCESS_KEY_ID"
    export RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY="$BACKUP_S3_SECRET_ACCESS_KEY"
    export RCLONE_CONFIG_OFFSITE_REGION="${BACKUP_S3_REGION:-auto}"
    # A bucket-scoped key usually cannot create or inspect buckets; don't try.
    export RCLONE_CONFIG_OFFSITE_NO_CHECK_BUCKET=true
    REMOTE="offsite:${BACKUP_S3_BUCKET}/${BACKUP_PREFIX:-ondatrace}"
fi

umask 077
WORK="$(mktemp -d /tmp/offsite-backup.XXXXXX)"
# All rclone settings come from the environment; an empty config file stops "config not found" noise.
: > "$WORK/rclone.conf"
export RCLONE_CONFIG="$WORK/rclone.conf"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
NAME="ondatrace-${STAMP}.dump.age"

# The table list and applied migrations, read from one database. Used to compare source with restore.
fingerprint() {
    psql -X -v ON_ERROR_STOP=1 -At "$@" -c "
        SELECT 'table ' || schemaname || '.' || tablename FROM pg_tables
         WHERE schemaname NOT IN ('pg_catalog', 'information_schema')
        UNION ALL
        SELECT 'migration ' || filename FROM schema_migrations
        ORDER BY 1"
}

log "dumping database"
fingerprint -d "$DATABASE_URL" > "$WORK/source.txt"
pg_dump --format=custom --compress=6 --no-password -d "$DATABASE_URL" -f "$WORK/db.dump"
DUMP_BYTES="$(wc -c < "$WORK/db.dump" | tr -d ' ')"
log "dump complete (${DUMP_BYTES} bytes)"

log "test-restoring into a throwaway database"
initdb -D "$WORK/pg" -U drill --auth=trust --no-sync -E UTF8 --locale=C > "$WORK/initdb.log" 2>&1     || { cat "$WORK/initdb.log"; exit 3; }
pg_ctl -D "$WORK/pg" -l "$WORK/pg.log" -o "-c listen_addresses='' -k $WORK -c fsync=off" -w start > /dev/null 2>&1     || { cat "$WORK/pg.log"; exit 3; }
SCRATCH_UP=1
createdb -h "$WORK" -U drill restore_check
pg_restore --exit-on-error --no-owner --no-privileges -h "$WORK" -U drill -d restore_check "$WORK/db.dump"
fingerprint -h "$WORK" -U drill -d restore_check > "$WORK/restored.txt"
pg_ctl -D "$WORK/pg" -m fast -w stop >/dev/null
SCRATCH_UP=0
rm -rf "$WORK/pg"

if ! cmp -s "$WORK/source.txt" "$WORK/restored.txt"; then
    log "restored copy does not match the source:"
    diff "$WORK/source.txt" "$WORK/restored.txt" | head -20 || true
    exit 3
fi
TABLES="$(grep -c '^table ' "$WORK/restored.txt" || true)"
MIGRATIONS="$(grep -c '^migration ' "$WORK/restored.txt" || true)"
[ "$TABLES" -gt 0 ] && [ "$MIGRATIONS" -gt 0 ] || { log "restored copy is empty"; exit 3; }
log "restore check passed (${TABLES} tables, ${MIGRATIONS} migrations)"

age -r "$BACKUP_AGE_RECIPIENT" -o "$WORK/$NAME" "$WORK/db.dump"
rm -f "$WORK/db.dump"
SHA="$(sha256sum "$WORK/$NAME" | cut -d' ' -f1)"
SIZE="$(wc -c < "$WORK/$NAME" | tr -d ' ')"
printf '{"file":"%s","created_utc":"%s","bytes":%s,"sha256":"%s","tables":%s,"migrations":%s,"restore_checked":true}\n' \
    "$NAME" "$STAMP" "$SIZE" "$SHA" "$TABLES" "$MIGRATIONS" > "$WORK/$NAME.json"

log "uploading $NAME"
rclone copyto --retries 5 --low-level-retries 10 "$WORK/$NAME" "$REMOTE/$NAME"
rclone copyto --retries 5 "$WORK/$NAME.json" "$REMOTE/$NAME.json"
UPLOADED="$(rclone size --json "$REMOTE/$NAME" | sed -n 's/.*"bytes":\([0-9]*\).*/\1/p')"
[ "$UPLOADED" = "$SIZE" ] || { log "uploaded size ${UPLOADED:-unknown} does not match local size $SIZE"; exit 4; }

log "removing offsite copies older than ${RETENTION_DAYS} days"
rclone delete --min-age "${RETENTION_DAYS}d" --include 'ondatrace-*.dump.age' --include 'ondatrace-*.dump.age.json' "$REMOTE"
KEPT="$(rclone lsf --include 'ondatrace-*.dump.age' "$REMOTE" | wc -l | tr -d ' ')"

log "done: $NAME (${SIZE} bytes, ${KEPT} backups kept offsite)"
heartbeat ""
