#!/usr/bin/env bash
# Nucleus backup: PostgreSQL (pg_dump -Fc) + uploaded-files volume, verified, with checksums.
# See deploy/BACKUP_AND_RESTORE.md. Run from the backend repository root, as a user that can
# run docker. Nothing is deleted or overwritten; each run writes a new timestamped folder.
#
#   deploy/backup.sh               # consistent: stops api + scheduler for the copy (~1 min)
#   deploy/backup.sh online        # no stop; tiny risk of a photo replaced mid-backup
#
# Settings (environment):
#   BACKUP_ROOT   where backups go          (default /var/backups/nucleus)
#   COMPOSE       compose command           (default: docker compose -f deploy/compose.prod.yml)
#   FILES_VOLUME  uploaded-files volume     (default nucleus_files)
set -euo pipefail

MODE="${1:-consistent}"
BACKUP_ROOT="${BACKUP_ROOT:-/var/backups/nucleus}"
COMPOSE="${COMPOSE:-docker compose -f deploy/compose.prod.yml}"
FILES_VOLUME="${FILES_VOLUME:-nucleus_files}"
# Same PostgreSQL 16 tools as the database container (pg_restore, tar, sha256sum).
TOOLS_IMAGE="postgres:16.16-alpine@sha256:a0aa83bb6b608d6d3471e79745b6be0fd25f09d1ae6a2ad87bb4b0074816ffbf"

case "$MODE" in consistent|online) ;; *) echo "usage: $0 [consistent|online]" >&2; exit 2 ;; esac

ts="$(date -u +%Y%m%dT%H%M%SZ)"
dir="${BACKUP_ROOT%/}/$ts"
db_file="nucleus-db-$ts.dump"
files_file="nucleus-files-$ts.tar.gz"
umask 077
mkdir -p "$dir"
owner="$(id -u):$(id -g)"   # files in the backup folder belong to whoever runs this script
echo "Backup $ts ($MODE) -> $dir"

stopped=no
restart_services() {
  if [ "$stopped" = yes ]; then
    $COMPOSE start api scheduler > /dev/null && echo "api and scheduler started again"
    stopped=no
  fi
}
trap restart_services EXIT

if [ "$MODE" = consistent ]; then
  # No uploads or scheduled writes while the database and files are copied.
  $COMPOSE stop api scheduler > /dev/null
  stopped=yes
  echo "api and scheduler stopped for the copy"
fi

# 1. Database: custom-format dump written inside the container, then copied out (no binary
#    data through the shell), then removed from the container.
$COMPOSE exec -T postgres sh -c \
  'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f /tmp/nucleus-backup.dump'
$COMPOSE cp postgres:/tmp/nucleus-backup.dump "$dir/$db_file" > /dev/null
$COMPOSE exec -T postgres rm -f /tmp/nucleus-backup.dump
revision="$($COMPOSE exec -T postgres sh -c \
  'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -tAc "SELECT version_num FROM alembic_version"' | tr -d '\r')"

# 2. Files: owners (uid 10001), permissions and folder structure preserved.
docker run --rm -v "$FILES_VOLUME":/files:ro -v "$dir":/backup "$TOOLS_IMAGE" sh -c "
  tar -C /files --numeric-owner -czpf /backup/$files_file . && chown $owner /backup/$files_file"

restart_services

# 3. Verify both archives can be read, record checksums and a manifest.
docker run --rm --user "$owner" -v "$dir":/backup "$TOOLS_IMAGE" sh -c "
  set -e
  pg_restore --list /backup/$db_file > /dev/null
  tar -tzf /backup/$files_file > /dev/null
  cd /backup && sha256sum $db_file $files_file > SHA256SUMS
  echo files_in_archive=\$(tar -tzf $files_file | grep -vc '/\$') > manifest.txt"
{
  echo "timestamp=$ts"
  echo "mode=$MODE"
  echo "alembic_revision=$revision"
  echo "files_volume=$FILES_VOLUME"
} >> "$dir/manifest.txt"

echo "Backup complete and verified:"
ls -l "$dir"
cat "$dir/manifest.txt"
