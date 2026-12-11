#!/usr/bin/env bash
set -euo pipefail
umask 077

if [[ $# != 2 || ! "$1" =~ ^(dev|prod)$ || ! "$2" =~ ^[0-9]{8}T[0-9]{6}Z$ ]]; then
    echo "Usage: $0 dev|prod RECOVERY_TIMESTAMP" >&2
    exit 1
fi
target="$1"
timestamp="$2"
source /etc/nucleus/aws.env
: "${BACKUP_BUCKET:?set BACKUP_BUCKET}"
export AWS_REGION

image=postgres:16.16-alpine@sha256:a0aa83bb6b608d6d3471e79745b6be0fd25f09d1ae6a2ad87bb4b0074816ffbf
bundle="$(mktemp -d)"
container="nucleus-restore-${bundle##*.}"
volume="$container-files"
db_volume="$container-db"
cleanup() {
    docker rm -f "$container" >/dev/null 2>&1 || true
    docker volume rm "$volume" >/dev/null 2>&1 || true
    docker volume rm "$db_volume" >/dev/null 2>&1 || true
    rm -f -- "$bundle/database.dump" "$bundle/uploads.tgz" "$bundle/SHA256SUMS" "$bundle/RESTORE_OK"
    rmdir -- "$bundle"
}
trap cleanup EXIT

origin="s3://$BACKUP_BUCKET/$target/$timestamp"
for file in database.dump uploads.tgz SHA256SUMS; do
    aws s3 cp "$origin/$file" "$bundle/$file" --only-show-errors
done
(cd "$bundle" && sha256sum database.dump uploads.tgz | diff -u SHA256SUMS -)
docker run -d --name "$container" --network none -v "$db_volume:/var/lib/postgresql/data" \
    -e POSTGRES_HOST_AUTH_METHOD=trust "$image" >/dev/null
for ((attempt=0; attempt<60; attempt++)); do
    # TCP readiness waits for the final server, not the temporary init server.
    if docker exec "$container" pg_isready -h 127.0.0.1 -U postgres >/dev/null 2>&1; then break; fi
    sleep 1
done
docker exec "$container" pg_isready -h 127.0.0.1 -U postgres
docker exec -i "$container" pg_restore -U postgres -d postgres \
    --no-owner --no-privileges --exit-on-error < "$bundle/database.dump"
revision="$(docker exec "$container" psql -U postgres -d postgres -Atc \
    "SELECT to_regclass('public.alembic_version')")"
if [[ -n "$revision" ]]; then
    revision="$(docker exec "$container" psql -U postgres -d postgres -Atc \
        'SELECT version_num FROM alembic_version')"
else
    revision="fresh-database"
fi
docker volume create "$volume" >/dev/null
docker run --rm -i --network none -v "$volume:/files" "$image" \
    tar -C /files -xzf - < "$bundle/uploads.tgz"

manifest_hash="$(sha256sum "$bundle/SHA256SUMS" | cut -d ' ' -f 1)"
printf 'Restored target=%s backup=%s revision=%s verified_at=%s\nmanifest_sha256=%s\n' \
    "$target" "$timestamp" "$revision" "$(date -u +%FT%TZ)" "$manifest_hash" > "$bundle/RESTORE_OK"
aws s3 cp "$bundle/RESTORE_OK" "$origin/RESTORE_OK" --only-show-errors
cat "$bundle/RESTORE_OK"
