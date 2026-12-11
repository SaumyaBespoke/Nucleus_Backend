#!/usr/bin/env bash
set -euo pipefail
umask 077

fail() { printf '%s\n' "$*" >&2; exit 1; }

[[ $# -ge 3 && $# -le 4 ]] || fail "Usage: $0 dev|prod API_DIGEST WEB_DIGEST [RECOVERY_POINT]"
export TARGET="$1"
api_digest="$2"
web_digest="$3"
recovery_point="${4:-}"
case "$TARGET" in
  dev) export CADDY_IP=172.30.10.10 ;;
  prod) export CADDY_IP=172.30.20.10 ;;
  *) fail "Choose dev or prod." ;;
esac
for digest in "$api_digest" "$web_digest"; do
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]] || fail "Use a sha256 image digest."
done

deploy_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
export NUCLEUS_CONFIG_DIR=/etc/nucleus
# This file and the deployed scripts must be writable only by the host administrator.
source "$NUCLEUS_CONFIG_DIR/aws.env"
[[ "${AWS_REGION:-}" =~ ^[a-z]{2}(-[a-z0-9]+)+-[0-9]+$ ]] || fail "Configure AWS_REGION."
[[ "${AWS_ACCOUNT_ID:-}" =~ ^[0-9]{12}$ ]] || fail "Configure AWS_ACCOUNT_ID."
export AWS_REGION

registry="$AWS_ACCOUNT_ID.dkr.ecr.$AWS_REGION.amazonaws.com"
export API_REF="$registry/nucleus-api@$api_digest"
export WEB_REF="$registry/nucleus-web@$web_digest"
env_dir="$NUCLEUS_CONFIG_DIR/$TARGET"
stack_file="$env_dir/stack.env"
unset PUBLIC_URL
app=(docker compose -p "nucleus-$TARGET" --env-file "$stack_file" -f "$deploy_dir/compose.aws-app.yml")
if [[ "${NUCLEUS_CLOUDWATCH_LOGS:-false}" == true ]]; then
    app+=(-f "$deploy_dir/compose.aws-app-logs.yml")
fi

# Both environments share one host. Serialize migrations and service replacement.
exec 9>"$NUCLEUS_CONFIG_DIR/release.lock"
flock -n 9 || fail "Another Nucleus deployment or backup is in progress."
"${app[@]}" config --quiet

if [[ "$TARGET" == prod ]]; then
    [[ "$recovery_point" =~ ^[0-9]{8}T[0-9]{6}Z$ ]] || fail "A verified Prod backup timestamp is required."
    : "${BACKUP_BUCKET:?set BACKUP_BUCKET in aws.env}"
    for object in database.dump uploads.tgz; do
        aws s3api head-object --bucket "$BACKUP_BUCKET" \
            --key "prod/$recovery_point/$object" >/dev/null
    done
    backup="s3://$BACKUP_BUCKET/prod/$recovery_point"
    manifest_hash="$(aws s3 cp "$backup/SHA256SUMS" - --only-show-errors | sha256sum | cut -d ' ' -f 1)"
    proof="$(aws s3 cp "$backup/RESTORE_OK" - --only-show-errors)"
    grep -Fxq "manifest_sha256=$manifest_hash" <<< "$proof" \
        || fail "The restore proof does not match the selected backup."
fi

export DOCKER_CONFIG
DOCKER_CONFIG="$(mktemp -d)"
trap 'rm -f -- "$DOCKER_CONFIG/config.json"; rmdir -- "$DOCKER_CONFIG" || true' EXIT
aws ecr get-login-password | docker login --username AWS --password-stdin "$registry"
"${app[@]}" pull api web
public_url="$(sed -n 's/^PUBLIC_URL=//p' "$stack_file")"
[[ "$public_url" =~ ^https://[a-zA-Z0-9][a-zA-Z0-9.-]+$ ]] || fail "Set PUBLIC_URL to the HTTPS site origin."
web_origin="$(docker image inspect --format '{{ index .Config.Labels "io.nucleus.public-api-url" }}' "$WEB_REF")"
[[ "$web_origin" == "$public_url" ]] || fail "Web image API URL does not match $TARGET."

# Check the real connection before running Alembic.
"${app[@]}" run -T --rm migrate python -c '
import sys
from sqlalchemy import text
from database import engine

expected = sys.argv[1]
if (engine.url.host, engine.url.database, engine.url.username) != ("postgres", expected, expected):
    raise SystemExit("The migration database URL does not match the target.")
with engine.connect() as conn:
    actual = tuple(conn.execute(text("select current_database(), current_user")).one())
if actual != (expected, expected):
    raise SystemExit("The connected database does not match the target.")
print(f"Verified target database: {expected}")
' "nucleus_$TARGET"

printf 'API_REF=%s\nWEB_REF=%s\n' "$API_REF" "$WEB_REF" > "$env_dir/pending.env"
"${app[@]}" stop scheduler api web
"${app[@]}" run -T --rm migrate
"${app[@]}" up -d --no-deps --no-build --pull never --wait --wait-timeout 120 api web scheduler
"${app[@]}" exec -T api python -c \
    "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/readyz', timeout=5).close()"
"${app[@]}" exec -T web node -e \
    "fetch('http://127.0.0.1:3000/login', {signal: AbortSignal.timeout(8000)}).then(r => process.exit(r.ok ? 0 : 1), () => process.exit(1))"

if [[ -f "$env_dir/release.env" ]]; then
    cp -- "$env_dir/release.env" "$env_dir/previous.env"
fi
mv -- "$env_dir/pending.env" "$env_dir/release.env"
printf 'Deployed %s: %s %s\n' "$TARGET" "$api_digest" "$web_digest"
