#!/bin/sh
# Backup and restore of what cannot be rebuilt: the app's Postgres schema and the stored
# documents (spec 020, FR-OPS-05..08). Runs in the Compose service `backup`.
#   backup.sh loop            one backup a day, checked every 10 minutes
#   backup.sh once            one backup now
#   backup.sh check           exit 1 when the newest backup is older than 26 h (healthcheck)
#   backup.sh restore STAMP   used by scripts/restore.sh; REPLACES the database and documents
# Connection: PGHOST, PGUSER, PGPASSWORD, PGDATABASE.
set -eu
umask 077

DEST=${BACKUP_DEST:-/backups}
OBJECTS=${OBJECTS_DIR:-/minio}
BUCKET=${S3_BUCKET:-documents}
KEEP=${BACKUP_KEEP_DAYS:-7}
KEEP_NEWEST=3
STAMPS='20[0-9][0-9][01][0-9][0-3][0-9]T[0-2][0-9][0-5][0-9][0-5][0-9]Z'

log() { printf '{"event":"%s","detail":"%s"}\n' "$1" "${2:-}"; }

# Names of finished backups, oldest first. A backup's age is in its name: copying a folder
# changes its modification time.
finished() { (cd "$DEST" && find . -mindepth 1 -maxdepth 1 -type d -name "$STAMPS") | cut -c3- | sort; }

# The name a backup made $1 minutes ago would have.
stamp_ago() { date -u -d "@$(($(date +%s) - $1 * 60))" +%Y%m%dT%H%M%SZ; }

# True when the newest backup is younger than $1 minutes.
fresh() { [ "$(finished | tail -n 1)" \> "$(stamp_ago "$1")" ]; }


once() {
  stamp=$(date -u +%Y%m%dT%H%M%SZ)
  # A folder of its own: the service and `make backup` can run at the same time, and a file lock
  # does not hold between containers on a mounted folder.
  part="$DEST/.partial-$(hostname)-$$"
  trap 'rm -rf "$part"' EXIT
  trap 'exit 143' TERM INT
  find "$DEST" -mindepth 1 -maxdepth 1 -name '.partial*' -mmin +1440 -exec rm -rf {} +
  mkdir -p "$part"
  # The database first: every document it names is then still in the later copy of the files.
  pg_dump --format=custom --schema=public --file="$part/postgres.dump"
  tar -czf "$part/documents.tar.gz" -C "$OBJECTS" "$BUCKET"
  pg_restore --list "$part/postgres.dump" >/dev/null
  gzip -t "$part/documents.tar.gz"
  (cd "$part" && sha256sum postgres.dump documents.tar.gz >SHA256SUMS)
  [ ! -e "$DEST/$stamp" ] # two runs in one second: one of them fails
  mv -T "$part" "$DEST/$stamp"
  log backup_done "$stamp"
  prune
}

# Only backups older than KEEP days, and never the newest three: after a long pause, one new
# backup must not remove every earlier one.
prune() {
  limit=$(stamp_ago $((KEEP * 1440)))
  finished | sort -r | tail -n "+$((KEEP_NEWEST + 1))" | while read -r old; do
    if [ "$limit" \> "$old" ]; then
      rm -rf "${DEST:?}/$old"
      log backup_pruned "$old"
    fi
  done
}

restore() {
  from="$DEST/$1"
  target=${RESTORE_OBJECTS_DIR:?set RESTORE_OBJECTS_DIR}
  (cd "$from" && sha256sum -c SHA256SUMS)
  # Files first, beside the current ones: a full disk stops here with nothing replaced.
  rm -rf "$target/.restore"
  # It holds personal data, so it goes away on a failure too.
  trap 'rm -rf "$target/.restore"' EXIT
  mkdir "$target/.restore"
  tar -xzf "$from/documents.tar.gz" -C "$target/.restore"
  # One transaction: a failure leaves the database as it was.
  {
    echo "SET lock_timeout = '15s';" # something still uses the tables: give up
    echo 'DROP SCHEMA public CASCADE;' # the dump creates it again
    pg_restore --no-owner --file=- "$from/postgres.dump"
    # The search index and the graph are rebuilt from the documents by the worker's sweeps.
    echo 'TRUNCATE public.chunk_index_state, public.graph_index_state;'
    echo "UPDATE public.departments SET status = 'provisioning' WHERE status = 'active';"
  } >"$target/.restore/restore.sql"
  psql --quiet --single-transaction --set ON_ERROR_STOP=1 --file="$target/.restore/restore.sql" >/dev/null
  if [ -e "$target/$BUCKET" ]; then mv "$target/$BUCKET" "$target/.restore/replaced"; fi
  mv "$target/.restore/$BUCKET" "$target/$BUCKET"
  log restore_done "$1"
}

case "${1:-loop}" in
  loop)
    while true; do
      if ! fresh 1440; then
        # A child process, so `set -e` stops a failed backup and the loop goes on.
        sh "$0" once || log backup_failed "next try in 10 minutes"
      fi
      sleep 600 &
      wait $!
    done
    ;;
  once) once ;;
  check) fresh 1560 ;;
  restore) restore "${2:?backup name}" ;;
  *) echo "unknown command: $1" >&2; exit 2 ;;
esac
