#!/bin/sh
# Restore drill for the offsite backups (docs/offsite_backups.md, "Restoring" steps 1-4).
#
# Downloads the newest copy from the bucket, checks its size and checksum against its manifest,
# decrypts it with the age private key, restores it into a throwaway Postgres inside this
# container, and checks the table and migration counts match the manifest. Prints counts only,
# never data or keys. Everything lives in the container and is gone when it exits.
#
# Run from the repository root on the owner's computer (the key never leaves it):
#   docker build -f backup/Dockerfile -t ondatrace-backup .
#   railway run --service ondatrace-backup -- sh -c 'docker run --rm \
#     -e BACKUP_S3_ENDPOINT -e BACKUP_S3_ACCESS_KEY_ID -e BACKUP_S3_SECRET_ACCESS_KEY \
#     -e BACKUP_S3_BUCKET -e BACKUP_S3_PROVIDER -e BACKUP_S3_REGION -e BACKUP_PREFIX \
#     -v "<folder holding ondatrace-backup-key.txt>:/key:ro" \
#     -v "$PWD/backup:/drill:ro" ondatrace-backup sh /drill/restore_drill.sh'
set -eu
umask 077
WORK="$(mktemp -d)"
trap 'pg_ctl -D "$WORK/pg" -m immediate stop >/dev/null 2>&1 || true; rm -rf "$WORK"' EXIT
log() { echo "[restore-drill] $*"; }

: "${BACKUP_S3_ENDPOINT:?}" "${BACKUP_S3_ACCESS_KEY_ID:?}" "${BACKUP_S3_SECRET_ACCESS_KEY:?}" "${BACKUP_S3_BUCKET:?}"
export RCLONE_CONFIG="$WORK/rclone.conf"; : > "$RCLONE_CONFIG"
export RCLONE_CONFIG_OFFSITE_TYPE=s3 RCLONE_CONFIG_OFFSITE_PROVIDER="${BACKUP_S3_PROVIDER:-Other}" \
       RCLONE_CONFIG_OFFSITE_ENDPOINT="$BACKUP_S3_ENDPOINT" RCLONE_CONFIG_OFFSITE_ACCESS_KEY_ID="$BACKUP_S3_ACCESS_KEY_ID" \
       RCLONE_CONFIG_OFFSITE_SECRET_ACCESS_KEY="$BACKUP_S3_SECRET_ACCESS_KEY" \
       RCLONE_CONFIG_OFFSITE_REGION="${BACKUP_S3_REGION:-auto}" RCLONE_CONFIG_OFFSITE_NO_CHECK_BUCKET=true
REMOTE="offsite:${BACKUP_S3_BUCKET}/${BACKUP_PREFIX:-ondatrace}"

NAME="$(rclone lsf --include 'ondatrace-*.dump.age' "$REMOTE" | sort | tail -n 1)"
[ -n "$NAME" ] || { log "no backups found in the bucket"; exit 3; }
log "copies in the bucket: $(rclone lsf --include 'ondatrace-*.dump.age' "$REMOTE" | wc -l | tr -d ' ')"
log "newest: $NAME"
rclone copyto "$REMOTE/$NAME" "$WORK/$NAME"
rclone copyto "$REMOTE/$NAME.json" "$WORK/manifest.json"
field() { sed -n "s/.*\"$1\":\"\{0,1\}\([^\",}]*\).*/\1/p" "$WORK/manifest.json"; }

[ "$(sha256sum "$WORK/$NAME" | cut -d' ' -f1)" = "$(field sha256)" ] || { log "checksum does not match the manifest"; exit 3; }
log "downloaded $(wc -c < "$WORK/$NAME" | tr -d ' ') bytes; checksum matches the manifest"

age -d -i "${BACKUP_KEY_FILE:-/key/ondatrace-backup-key.txt}" -o "$WORK/db.dump" "$WORK/$NAME"
rm -f "$WORK/$NAME"
log "decrypted with the private key"

initdb -D "$WORK/pg" -U drill --auth=trust --no-sync -E UTF8 --locale=C >/dev/null
pg_ctl -D "$WORK/pg" -l "$WORK/pg.log" -o "-c listen_addresses='' -k $WORK -c fsync=off" -w start >/dev/null
createdb -h "$WORK" -U drill drill
pg_restore --exit-on-error --no-owner --no-privileges -h "$WORK" -U drill -d drill "$WORK/db.dump"
rm -f "$WORK/db.dump"
q() { psql -h "$WORK" -U drill -d drill -Atc "$1"; }
TABLES="$(q "SELECT count(*) FROM information_schema.tables WHERE table_schema='public' AND table_type='BASE TABLE'")"
MIGRATIONS="$(q "SELECT count(*) FROM schema_migrations")"
log "restored: $TABLES tables, $MIGRATIONS migrations (manifest: $(field tables) tables, $(field migrations) migrations)"
log "rows: $(q "SELECT count(*) FROM orgs") organizations, $(q "SELECT count(*) FROM users") users, $(q "SELECT count(*) FROM projects") projects"
[ "$TABLES" = "$(field tables)" ] && [ "$MIGRATIONS" = "$(field migrations)" ] || { log "counts do not match the manifest"; exit 3; }
log "PASSED: the newest offsite copy downloads, decrypts and restores"
