#!/usr/bin/env bash
set -euo pipefail
umask 077

[[ $# == 1 && ( "$1" == dev || "$1" == prod ) ]] || { echo "Usage: $0 dev|prod" >&2; exit 1; }
export TARGET="$1"
export NUCLEUS_CONFIG_DIR=/etc/nucleus
if [[ "$TARGET" == dev ]]; then
    export CADDY_IP=172.30.10.10
else
    export CADDY_IP=172.30.20.10
fi
deploy_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
source "$NUCLEUS_CONFIG_DIR/aws.env"
: "${BACKUP_BUCKET:?set BACKUP_BUCKET}"
export AWS_REGION
env_dir="$NUCLEUS_CONFIG_DIR/$TARGET"
infra=(docker compose -p nucleus-shared --env-file "$NUCLEUS_CONFIG_DIR/shared.env" -f "$deploy_dir/compose.aws-shared.yml")
app=(docker compose -p "nucleus-$TARGET" --env-file "$env_dir/stack.env" --env-file "$env_dir/release.env" -f "$deploy_dir/compose.aws-app.yml")

exec 9>"$NUCLEUS_CONFIG_DIR/release.lock"
flock -n 9 || { echo "Another Nucleus deployment or backup is in progress." >&2; exit 1; }
if [[ -e "$env_dir/pending.env" ]]; then
    echo "Resolve the pending deployment before capturing a release backup." >&2
    exit 1
fi

bundle="$(mktemp -d)"
timestamp="$(date -u +%Y%m%dT%H%M%SZ)"
stopped=()
cleanup() {
    if (( ${#stopped[@]} )); then "${app[@]}" start "${stopped[@]}"; fi
    if [[ -f "$bundle/SHA256SUMS" ]]; then
        printf 'Local backup retained at %s\n' "$bundle"
    fi
}
trap cleanup EXIT

if [[ -f "$env_dir/release.env" ]]; then
    running=$("${app[@]}" ps --services --status running api scheduler)
    while IFS= read -r service; do
        [[ "$service" != api && "$service" != scheduler ]] || stopped+=("$service")
    done <<< "$running"
    if (( ${#stopped[@]} )); then "${app[@]}" stop "${stopped[@]}"; fi
fi

"${infra[@]}" exec -T postgres pg_dump -U postgres -Fc "nucleus_$TARGET" > "$bundle/database.dump"
"${infra[@]}" exec -T postgres pg_restore --list < "$bundle/database.dump" > /dev/null
volume="nucleus-$TARGET"_files
if docker volume inspect "$volume" >/dev/null 2>&1; then
    postgres_container=$("${infra[@]}" ps -q postgres)
    postgres_image=$(docker inspect --format '{{.Image}}' "$postgres_container")
    docker run --rm --network none -v "$volume:/files:ro" "$postgres_image" \
        tar -C /files -czf - . > "$bundle/uploads.tgz"
else
    [[ ! -f "$env_dir/release.env" ]] || { echo "Expected uploads volume is missing." >&2; exit 1; }
    mkdir "$bundle/empty"
    tar -C "$bundle/empty" -czf "$bundle/uploads.tgz" .
fi
tar -tzf "$bundle/uploads.tgz" > /dev/null
if (( ${#stopped[@]} )); then
    "${app[@]}" start "${stopped[@]}"
    stopped=()
fi

(cd "$bundle" && sha256sum database.dump uploads.tgz > SHA256SUMS)
destination="s3://$BACKUP_BUCKET/$TARGET/$timestamp"
if [[ -f "$env_dir/release.env" ]]; then
    aws s3 cp "$env_dir/release.env" "$destination/release.env" --only-show-errors
fi
for file in database.dump uploads.tgz SHA256SUMS; do
    aws s3 cp "$bundle/$file" "$destination/$file" --only-show-errors
done
printf 'Backup uploaded: %s\nRecovery timestamp: %s\n' "$destination" "$timestamp"
