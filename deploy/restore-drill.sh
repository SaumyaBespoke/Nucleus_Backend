#!/usr/bin/env bash
# Nucleus restore drill: restore one backup folder (made by deploy/backup.sh) into a separate,
# disposable Compose project and verify it. It never touches the running stack, its volumes or
# its settings files: the drill generates its own throwaway settings and database password.
# See deploy/BACKUP_AND_RESTORE.md.
#
#   deploy/restore-drill.sh /var/backups/nucleus/20270101T020000Z
#
# Settings (environment):
#   DRILL_PROJECT   Compose project name (must contain "restore-drill"; default nucleus-restore-drill)
#   DRILL_WORKDIR   folder for the drill's generated settings (default: a new temporary folder)
#   KEEP_DRILL=1    leave the drill containers and volumes running for inspection
#   API_IMAGE / API_VERSION   image to test with (default: as in compose.prod.yml)
set -euo pipefail

BACKUP_DIR="${1:?usage: $0 <backup folder>}"
BACKUP_DIR="${BACKUP_DIR%/}"
PROJECT="${DRILL_PROJECT:-nucleus-restore-drill}"
case "$PROJECT" in *restore-drill*) ;; *) echo "DRILL_PROJECT must contain 'restore-drill'" >&2; exit 2 ;; esac
TOOLS_IMAGE="postgres:16.16-alpine@sha256:a0aa83bb6b608d6d3471e79745b6be0fd25f09d1ae6a2ad87bb4b0074816ffbf"

db_file="$(cd "$BACKUP_DIR" && ls nucleus-db-*.dump | head -1)"
files_file="$(cd "$BACKUP_DIR" && ls nucleus-files-*.tar.gz | head -1)"
work="${DRILL_WORKDIR:-$(mktemp -d)}"
mkdir -p "$work"
umask 077

secret() { od -An -tx1 -N24 /dev/urandom | tr -d ' \n'; }
cat > "$work/drill.env" <<EOF
PUBLIC_URL=https://restore-drill.invalid
SITE_ADDRESS=http://restore-drill.invalid
ACME_EMAIL=drill@example.invalid
COMPOSE_PROFILES=db
POSTGRES_DB=nucleus
POSTGRES_USER=nucleus
POSTGRES_PASSWORD=$(secret)
API_ENV_FILE=$work/drill-api.env
WEB_ENV_FILE=$work/drill-web.env
EDGE_SUBNET=${DRILL_EDGE_SUBNET:-172.30.250.0/24}
CADDY_IP=${DRILL_CADDY_IP:-172.30.250.10}
EOF
[ -n "${API_IMAGE:-}" ] && echo "API_IMAGE=$API_IMAGE" >> "$work/drill.env"
[ -n "${API_VERSION:-}" ] && echo "API_VERSION=$API_VERSION" >> "$work/drill.env"
[ -n "${NUCLEUS_VERSION:-}" ] && echo "NUCLEUS_VERSION=$NUCLEUS_VERSION" >> "$work/drill.env"
printf 'JWT_SECRET=%s%s\nAPP_TIMEZONE=Asia/Kolkata\n' "$(secret)" "$(secret)" > "$work/drill-api.env"
printf 'NEXTAUTH_SECRET=%s\n' "$(secret)" > "$work/drill-web.env"

# Shell variables would override the drill settings: clear the ones Compose reads.
DC="env -u DATABASE_URL -u CORS_ALLOW_ORIGINS -u COMPOSE_PROFILES -u API_ENV_FILE -u WEB_ENV_FILE \
  docker compose -p $PROJECT --env-file $work/drill.env -f deploy/compose.prod.yml"

cleanup() {
  if [ "${KEEP_DRILL:-0}" = 1 ]; then
    echo "KEEP_DRILL=1: drill left running (project $PROJECT). Remove it later with:"
    echo "  docker compose -p $PROJECT rm -sf && docker network rm ${PROJECT}_edge ${PROJECT}_data && docker volume rm ${PROJECT}_pgdata ${PROJECT}_files"
  else
    $DC rm -sf > /dev/null 2>&1 || true
    docker network rm "${PROJECT}_edge" "${PROJECT}_data" > /dev/null 2>&1 || true
    docker volume rm "${PROJECT}_pgdata" "${PROJECT}_files" > /dev/null 2>&1 || true
    echo "Drill resources removed (project $PROJECT only)."
  fi
  [ -z "${DRILL_WORKDIR:-}" ] && rm -rf "$work"
  return 0
}
trap cleanup EXIT

echo "== 1. Checksums"
docker run --rm -v "$BACKUP_DIR":/backup:ro "$TOOLS_IMAGE" sh -c "cd /backup && sha256sum -c SHA256SUMS"

echo "== 2. Fresh database and files volume (project $PROJECT)"
$DC create api > /dev/null 2>&1             # creates the drill's containers, network and volumes
$DC up -d --wait postgres > /dev/null 2>&1

echo "== 3. Restore the database"
$DC cp "$BACKUP_DIR/$db_file" postgres:/tmp/restore.dump > /dev/null
$DC exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner \
  --role="$POSTGRES_USER" --exit-on-error /tmp/restore.dump && rm -f /tmp/restore.dump'
echo "restored $db_file"

echo "== 4. Restore the files"
docker run --rm -v "${PROJECT}_files":/files -v "$BACKUP_DIR":/backup:ro "$TOOLS_IMAGE" \
  tar -C /files --numeric-owner -xzpf "/backup/$files_file"
echo "restored $files_file"

echo "== 5. Migrations"
current="$($DC run --rm --no-deps migrate python -m alembic current 2>/dev/null | awk '{print $1}' | tail -1)"
head="$($DC run --rm --no-deps migrate python -m alembic heads 2>/dev/null | awk '{print $1}' | tail -1)"
echo "restored revision: $current; this image's head: $head"
if [ "$current" != "$head" ]; then
  echo "Applying newer migrations to the restored copy (as a deployment of this image would):"
  $DC run --rm --no-deps migrate
fi

echo "== 6. API on the restored data"
$DC up -d --no-deps --wait api > /dev/null 2>&1
$DC exec -T api python - <<'PY'
import sys, urllib.request
from pathlib import Path
import models.user, models.employeeDetails, models.leaves  # noqa: F401  (relationships)
from sqlalchemy import text
from database import SessionLocal
from services import uploads

problems = []
ready = urllib.request.urlopen("http://127.0.0.1:8000/readyz", timeout=10).status
print(f"/readyz: {ready}")
db = SessionLocal()
count = lambda sql: db.execute(text(sql)).scalar()
for table in ("nc_user", "nc_employee_details", "nc_employee_document", "nc_job_posting", "nc_referral",
              "nc_leave_request", "nc_leave_transaction", "nc_leave_outbox", "nc_notification"):
    exists = count(f"SELECT to_regclass('public.{table}') IS NOT NULL")
    print(f"rows {table}: {count(f'SELECT count(*) FROM {table}') if exists else 'table missing'}")

checked = 0
rows = db.execute(text(
    "SELECT employee_code, profile_photograph FROM nc_employee_details "
    "WHERE profile_photograph IS NOT NULL AND coalesce(deleted, false) = false")).all()
rows += db.execute(text(
    "SELECT employee_code, file_path FROM nc_employee_document WHERE coalesce(deleted, false) = false")).all()
for code, reference in rows:
    checked += 1
    try:
        path = uploads.resolve_stored_file(code, reference)
        if path.stat().st_uid != 10001:
            problems.append(f"wrong owner: employee {code}")
    except Exception as exc:  # 403/404 from the resolver
        problems.append(f"missing employee file: employee {code} ({getattr(exc, 'status_code', type(exc).__name__)})")
for job_id, reference in db.execute(text("SELECT job_id, pdf_file_path FROM nc_job_posting WHERE pdf_file_path IS NOT NULL")).all():
    checked += 1
    if not (uploads.storage_root() / "JD" / f"{job_id}.pdf").is_file():
        problems.append(f"missing job description: job {job_id}")
resumes = {p.stem for p in (uploads.storage_root() / "resumes").glob("*.pdf")}
referrals = {str(r) for (r,) in db.execute(text("SELECT ref_id FROM nc_referral")).all()}
print(f"file references checked: {checked}; resumes on disk: {len(resumes)} "
      f"(all belong to a referral: {resumes <= referrals})")
if not resumes <= referrals:
    problems.append(f"{len(resumes - referrals)} resume file(s) without a referral row")
for problem in problems:
    print("PROBLEM:", problem)
print("RESULT:", "PASS" if not problems and ready == 200 else "FAIL")
sys.exit(1 if problems or ready != 200 else 0)
PY
echo "Restore drill passed for $(basename "$BACKUP_DIR")."
