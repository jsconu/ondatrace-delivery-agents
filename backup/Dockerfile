# Image for the ondatrace-backup Railway cron service (issue #66). Kept separate from the app image:
# it needs the PostgreSQL 18 client tools (matching production's server version) plus a throwaway
# server for the restore check, and none of the app's Python code.
FROM postgres:18-alpine

RUN apk add --no-cache age rclone curl ca-certificates

COPY backup/offsite_backup.sh /usr/local/bin/offsite_backup.sh
RUN chmod 0755 /usr/local/bin/offsite_backup.sh

# initdb/postgres refuse to run as root; the postgres user owns nothing but /tmp scratch space here.
USER postgres
WORKDIR /tmp

# Override the image's postgres-server entrypoint: this container runs one backup and exits.
ENTRYPOINT []
CMD ["/usr/local/bin/offsite_backup.sh"]
