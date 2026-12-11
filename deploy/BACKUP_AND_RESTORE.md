# Nucleus backup and restore

## AWS RDS

This section applies when the single-environment Compose stack uses a remote
RDS database. The commands for the bundled Postgres container below use a
different database endpoint. The shared EC2 architecture uses
[its own backup and restore drill](AWS.md#backup-and-recovery).

1. Enable RDS automated backups and set the approved retention. Before a release
   that changes the schema, pause the API, scheduler and any external writers.
   Create an RDS snapshot and record its identifier and the database revision.
2. Archive the existing uploads volume during the same maintenance window.
   Retain the upload archive and checksum in private S3 with the snapshot
   identifier and release digests. Preserve the referenced S3 document versions
   and the application's data-encryption key. Resume writers after the snapshot
   and uploads archive are complete.
3. For a drill, restore the snapshot to a new private RDS instance. Give it a
   separate EC2 test client or security group. Restore uploads into a scratch
   volume and configure a test app with the restored endpoint and the AWS CA
   bundle using verify-full. Keep the scheduler and external publishers disabled.
4. Verify the Alembic revision, sign-in and an uploaded document before recording
   the recovery result. For a rollback that requires data recovery, use the
   matched snapshot and upload archive instead of downgrading a destructive
   migration. Keep the original database available until the recovery is verified.

[AWS RDS backup and restore](https://docs.aws.amazon.com/AmazonRDS/latest/UserGuide/CHAP_CommonTasks.BackupRestore.html)

Applies to the production Docker Compose stack (`deploy/compose.prod.yml`) with PostgreSQL in a
container. Run commands from the backend repository root on the server (Linux, bash) unless a
PowerShell section says otherwise. `DC` below means:

```bash
DC="docker compose -f deploy/compose.prod.yml"
```

## 1. What has to be backed up

| What | Where | How |
| --- | --- | --- |
| Database | volume `nucleus_pgdata` (container `postgres`) | `pg_dump -Fc` (logical dump) |
| Uploaded files: employee photos and documents, `JD/`, `resumes/` | volume `nucleus_files` (`/var/lib/nucleus/files` in `api`) | `tar` with owners and permissions |
| Settings and secrets: `deploy/.env`, `deploy/api.env`, `deploy/web.env`, `deploy/secrets/*` | the server | keep a copy in the team's password manager or secret store, **not** next to the data backups |
| HR policy files and payslips | Google Drive / S3 (outside the server) | covered by those services' own retention; not in these backups |
| TLS certificates | volume `nucleus_caddy_data` | optional: Caddy obtains new ones automatically |

The database and the files belong together: database rows (`profile_photograph`,
`nc_employee_document.file_path`, job postings, referrals) point at files in the volume. Always
back them up in the same run and restore them from the same run.

## 2. Taking a backup

```bash
sudo install -d -m 700 -o "$USER" /var/backups/nucleus    # once
bash deploy/backup.sh                                     # consistent (recommended)
```

`deploy/backup.sh` writes a new folder `/var/backups/nucleus/<UTC timestamp>/` containing:

- `nucleus-db-<ts>.dump`: `pg_dump -Fc` of the application database;
- `nucleus-files-<ts>.tar.gz`: the whole `nucleus_files` volume, numeric owners (uid 10001),
  permissions and folder structure preserved;
- `SHA256SUMS` and `manifest.txt` (timestamp, mode, Alembic revision, number of files).

It checks that both archives can be read (`pg_restore --list`, `tar -t`) before finishing, and
never deletes or overwrites anything.

**Consistency.** By default the script stops `api` and `scheduler` while it copies (usually
well under a minute for this size), then starts them again, even if the backup fails. The web
app stays up and shows "services not responding" meanwhile. This matters because an upload
writes the file before the database commit, and replacing a profile photo deletes the old file
after the commit: copying the database and the files at different moments can otherwise
produce a database row whose file is missing. `bash deploy/backup.sh online` skips the stop
(no interruption, small risk of exactly that case); the restore drill would report it.

Options (environment variables): `BACKUP_ROOT` (default `/var/backups/nucleus`), `COMPOSE`,
`FILES_VOLUME` (default `nucleus_files`).

**Schedule** it daily at a quiet time, e.g. with the deploying user's crontab
(`crontab -e`):

```cron
30 1 * * * cd /opt/nucleus/nucleus_upt_be && bash deploy/backup.sh >> /var/backups/nucleus/backup.log 2>&1
```

Also run it manually **before every deployment that contains migrations** and before any
restore.

### Location and retention

- `/var/backups/nucleus` is outside the containers but on the same server. Copy each backup
  off the server as well (another machine now; an S3 bucket with encryption and lifecycle rules
  once AWS is available). Backups contain personal data: keep them encrypted and access-limited.
- Suggested retention: 14 daily, 8 weekly, 6 monthly, plus the pre-release backup of the
  current and previous release. Prune only inside the backup folder, for example
  `find /var/backups/nucleus -mindepth 1 -maxdepth 1 -type d -mtime +14 -print` first, then the
  same with `-exec rm -rf {} +` once the list is right (keep weekly/monthly copies elsewhere).

## 3. Restore drill (do this monthly and before relying on a backup)

```bash
bash deploy/restore-drill.sh /var/backups/nucleus/<timestamp>
```

The drill restores into a **separate, disposable Compose project** (`nucleus-restore-drill`)
with its own database, files volume, network and generated throwaway settings. It never
touches the running stack, its volumes or its settings files. It:

1. verifies `SHA256SUMS`;
2. restores the dump into a fresh database (`pg_restore --no-owner --exit-on-error`);
3. restores the files into a fresh volume (owners and permissions kept);
4. compares the restored Alembic revision with the image's head and applies newer migrations
   to the copy if needed;
5. starts the API on the copy, checks `/readyz`, row counts of the main tables, and that every
   profile photo, employee document and job description referenced in the database exists in
   the restored volume with owner 10001; resume files must belong to a referral;
6. prints `RESULT: PASS` or the problems found, then removes the drill project (only resources
   named `*restore-drill*`). `KEEP_DRILL=1` leaves it running for inspection.

Test a specific image with `API_IMAGE=... API_VERSION=...`. The drill needs ~1 GB of free disk
for a database of this size and briefly uses the subnet `172.30.250.0/24`
(`DRILL_EDGE_SUBNET` to change).

**Last performed:** 2026-12-09 on a local isolated test stack (see the Phase 4.8 report): PASS,
plus a byte-identical photo download through the restored API, a rejected tampered archive and a
reported missing file. Record each production drill here or in the operations log.

## 4. Restoring production (recovery)

Use only when the live data is damaged or lost. Nothing below deletes the current database or
volume; they are kept until you decide otherwise.

1. **Pick the backup and drill it first:** `bash deploy/restore-drill.sh <backup folder>` must
   pass.
2. **Save the current state**, even if broken: `bash deploy/backup.sh online`.
3. **Stop the application** (Caddy keeps answering with 502/503):
   ```bash
   $DC stop web api scheduler
   ```
4. **Keep the current database under another name and restore into a new one:**
   ```bash
   TS=$(date -u +%Y%m%dT%H%M%SZ)
   BK=/var/backups/nucleus/<timestamp>
   $DC exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d postgres -v ON_ERROR_STOP=1 \
     -c "ALTER DATABASE \"$POSTGRES_DB\" RENAME TO \"${POSTGRES_DB}_before_restore_'"$TS"'\"" \
     -c "CREATE DATABASE \"$POSTGRES_DB\" OWNER \"$POSTGRES_USER\""'
   $DC cp "$BK"/nucleus-db-*.dump postgres:/tmp/restore.dump
   $DC exec -T postgres sh -c 'pg_restore -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner \
     --role="$POSTGRES_USER" --exit-on-error /tmp/restore.dump && rm -f /tmp/restore.dump'
   ```
   The rename fails if anything is still connected; check step 3 (and that no `migrate` or
   manual `run` container is running).
5. **Restore the files into the existing volume** (adds and overwrites files from the backup;
   files created after the backup stay, unreferenced and harmless):
   ```bash
   docker run --rm -v nucleus_files:/files -v "$BK":/backup:ro \
     postgres:16.16-alpine tar -C /files --numeric-owner -xzpf "/backup/$(basename "$BK"/nucleus-files-*.tar.gz)"
   ```
6. **Start everything** (migrate brings the restored schema to the running image's head):
   ```bash
   $DC up -d --no-build --wait
   ```
7. **Verify:** `/readyz` (see RUNBOOK), sign in, open a profile photo and a document, check
   `$DC logs --tail 100 api scheduler`.
8. When satisfied (days later), the kept database can be dropped deliberately:
   `$DC exec -T postgres psql -U nucleus -d postgres -c 'DROP DATABASE "nucleus_before_restore_<ts>"'`.

**Restoring only one of the two** (database or files) is possible but must be checked: an
older database with newer files is usually fine (extra files are unused); newer database rows
with older files can point at missing files. Run the drill with `KEEP_DRILL=1` on the intended
combination and look at the reference check before doing it in production.

**Never** use `docker compose down -v`, `docker volume rm`, `docker volume prune` or
`docker system prune --volumes` as part of a backup or restore, and never restore into the
development databases.

## 5. PowerShell equivalents (local Windows administration)

From the backend repository root in PowerShell. Binary output is never piped through
PowerShell (it would corrupt the dump): the dump is written inside the container and copied out.

```powershell
$ts  = (Get-Date).ToUniversalTime().ToString("yyyyMMddTHHmmssZ")
$dir = "C:\nucleus-backups\$ts"
New-Item -ItemType Directory -Force $dir | Out-Null
docker compose -f deploy/compose.prod.yml stop api scheduler
docker compose -f deploy/compose.prod.yml exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc -f /tmp/nucleus-backup.dump'
docker compose -f deploy/compose.prod.yml cp postgres:/tmp/nucleus-backup.dump "$dir\nucleus-db-$ts.dump"
docker compose -f deploy/compose.prod.yml exec -T postgres rm -f /tmp/nucleus-backup.dump
docker run --rm -v nucleus_files:/files:ro -v "${dir}:/backup" postgres:16.16-alpine tar -C /files --numeric-owner -czpf "/backup/nucleus-files-$ts.tar.gz" .
docker compose -f deploy/compose.prod.yml start api scheduler
Get-FileHash "$dir\*" -Algorithm SHA256 | Format-Table Hash, Path
```

Check a backup without restoring it:

```powershell
docker run --rm -v "${dir}:/backup:ro" postgres:16.16-alpine sh -c "pg_restore --list /backup/nucleus-db-$ts.dump > /dev/null && tar -tzf /backup/nucleus-files-$ts.tar.gz > /dev/null && echo readable"
```

The restore drill script runs from Git Bash on Windows (Docker Desktop):

```powershell
$env:MSYS_NO_PATHCONV = "1"; $env:DRILL_WORKDIR = "C:/nucleus-backups/drill"
& "C:\Program Files\Git\bin\bash.exe" deploy/restore-drill.sh "C:/nucleus-backups/$ts"
```
