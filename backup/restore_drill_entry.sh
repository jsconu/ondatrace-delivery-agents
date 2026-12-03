#!/bin/sh
# Container entry for restore_drill.sh when the key folder is mounted from Windows or macOS and
# the postgres user can't read it: copy the key to a file only postgres can read, then drill.
set -eu
install -o postgres -m 600 /key/ondatrace-backup-key.txt /tmp/drill-key
export BACKUP_KEY_FILE=/tmp/drill-key
cd /tmp
exec su -p postgres -s /bin/sh -c 'sh /drill/restore_drill.sh'
