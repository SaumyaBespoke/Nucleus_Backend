# Nucleus production runbook

Concise operating procedures for the Docker Compose deployment. Configuration details are in
[`DEPLOYMENT.md`](../DEPLOYMENT.md); backups in [`BACKUP_AND_RESTORE.md`](BACKUP_AND_RESTORE.md).
All commands run on the server from the backend checkout, e.g. `/opt/nucleus/nucleus_upt_be`:

```bash
DC="docker compose -f deploy/compose.prod.yml"
```

Services: `postgres`, `migrate` (one-off), `api`, `scheduler`, `web`, `caddy`. Only `caddy`
publishes ports (80/443). Volumes: `nucleus_pgdata`, `nucleus_files`, `nucleus_caddy_data`,
`nucleus_caddy_config`.

## 1. First deployment on a new host

**Host** (to be created once AWS access is approved; not yet done):

- Linux VM (e.g. Ubuntu 24.04 LTS on EC2), 2 vCPU / 4 GB RAM is ample for ~40 users; 30 GB+
  disk (database, uploads, local backups, images).
- Security group / firewall: **80 and 443 from anywhere** (HTTP is needed for certificate
  issuance and redirects); 22 only from administrators' addresses; nothing else. Never open
  5432, 8000 or 3000.
- DNS: an `A` record for the site name (e.g. `hr.example.com`) pointing at the server's fixed
  public IP (Elastic IP), created **before** the first start so Caddy can obtain a certificate.

**Docker:** install Docker Engine and the Compose plugin from Docker's official repository,
add the deploying user to the `docker` group, and cap container log size once in
`/etc/docker/daemon.json`, then restart Docker:

```json
{ "log-driver": "json-file", "log-opts": { "max-size": "20m", "max-file": "5" } }
```

**Checkout and settings:**

```bash
sudo install -d -o "$USER" /opt/nucleus && cd /opt/nucleus
git clone https://github.com/BespokeTechnology-co/nucleus_be.git nucleus_upt_be   # backend only
cd nucleus_upt_be && git checkout <release tag>
cp deploy/.env.example deploy/.env
cp deploy/api.env.example deploy/api.env
cp deploy/web.env.example deploy/web.env
chmod 600 deploy/.env deploy/api.env deploy/web.env
```

Fill them in (generation commands are in the files): `PUBLIC_URL`, `SITE_ADDRESS`,
`ACME_EMAIL`, `POSTGRES_PASSWORD`, `JWT_SECRET`, `DATA_ENCRYPTION_KEY`, `NEXTAUTH_SECRET`,
`APP_TIMEZONE=Asia/Kolkata`, AI provider key, and Drive/S3 settings if used (credential files
in `deploy/secrets/`, see its README). Keep a copy of all secrets in the team's secret store.
The frontend checkout is not needed when using published images.

**Images from GHCR** (read-only token; see DEPLOYMENT.md, "Pulling images on the server"):

```bash
docker login ghcr.io -u <github-user>           # token with read:packages only
```

In `deploy/.env`: `API_IMAGE=ghcr.io/bespoketechnology-co/nucleus-api`, `API_VERSION=vX.Y.Z`,
`WEB_IMAGE=ghcr.io/bespoketechnology-co/nucleus-web`, `WEB_VERSION=vX.Y.Z`. The web image must
have been built with this deployment's `NEXT_PUBLIC_API_URL` (the frontend repository
variable); otherwise sign-in calls the wrong address.

**Start:**

```bash
$DC pull api web migrate scheduler
$DC up -d --no-build --wait            # postgres -> migrate -> api/scheduler -> web -> caddy
$DC ps -a                              # migrate "Exited (0)", others "Up (healthy)"/"Up"
```

Then: open `https://<site>/login`; check the certificate; sign in with an existing account
(creating the first HR/Super Admin accounts follows the existing administration process and
is not covered here); set up backups (BACKUP_AND_RESTORE.md, cron) and run one restore drill.

## 2. Health checks

```bash
$DC ps
$DC exec -T api python -c "import urllib.request as u; print(u.urlopen('http://127.0.0.1:8000/readyz', timeout=5).read().decode())"
curl -fsS -o /dev/null -w '%{http_code}\n' https://<site>/login            # 200
curl -fsS https://<site>/api/auth/providers > /dev/null && echo web-ok
```

`/healthz` (process alive) and `/readyz` (database reachable) are internal only; from outside
they return 404 by design.

## 3. Logs

```bash
$DC logs -f --tail 200 api          # requests, errors (no stack traces sent to clients)
$DC logs -f --tail 200 web          # Next.js and NextAuth
$DC logs -f --tail 200 caddy        # TLS certificates, upstream errors
$DC logs -f --tail 200 scheduler    # "job <name> started/finished/failed"
$DC logs migrate                    # last migration run
$DC logs --since 1h api | grep -E " ERROR | 5[0-9][0-9] "
```

Logs are the containers' stdout, kept by Docker (rotated by the daemon setting above). There is
no central log store yet.

## 4. Restarting services

| Service | Command | Notes |
| --- | --- | --- |
| api | `$DC restart api` | drains up to 75 s (AI turns); rate-limit counters reset |
| scheduler | `$DC restart scheduler` | stops between jobs; no job runs twice |
| web | `$DC restart web` | brief 502 for page loads |
| caddy | `$DC exec caddy caddy reload --config /etc/caddy/Caddyfile` | after Caddyfile changes; no downtime |
| postgres | `$DC restart postgres` | only if necessary; api/scheduler reconnect automatically |

Changed settings files need the containers recreated, not restarted: `$DC up -d --no-build`.
Never `down -v`.

## 5. Updating to a new version

1. Read the release notes (migrations? settings?).
2. `bash deploy/backup.sh` (always before migrations).
3. `git fetch --tags && git checkout <new tag>` (Compose file, Caddyfile, docs).
4. Set `API_VERSION` / `WEB_VERSION` in `deploy/.env`.
5. `$DC pull api web migrate scheduler && $DC up -d --no-build --wait`.
6. Check `$DC ps -a`, `$DC logs migrate`, section 2, and a sign-in.

If `migrate` fails, the previous `api`/`scheduler` keep running and the new ones are not
started; see section 8.

## 6. Rolling back

1. Set the previous `API_VERSION` / `WEB_VERSION` in `deploy/.env` (and check out the previous
   tag if the Compose file changed).
2. `$DC pull api web migrate scheduler && $DC up -d --no-build --wait`.

**Migrations are not reversed.** The previous image then runs on the newer schema. Nucleus
migrations so far are additive, so that usually works, but check the release notes: revision
`20261207_30` cannot be downgraded and `20261121_23`'s downgrade deletes notification history.
If the old version cannot work with the new schema, restore the pre-update backup
(BACKUP_AND_RESTORE.md, section 4). Never run `alembic downgrade` in production without a
reviewed plan.

## 7. Scheduled jobs

```bash
$DC exec scheduler python -m workers.scheduler list      # jobs, schedules, enabled
$DC logs --since 24h scheduler | grep -E "finished|failed|skipped"
$DC run --rm --no-deps scheduler python -m workers.scheduler run-once outbox-recovery
```

Current state (see DEPLOYMENT.md, "Scheduled jobs"): `outbox` and `outbox-recovery` on;
`approval-reminders` daily at 11:00 IST for requests pending 2+ days; `accrual` on once
`LEAVE_ACCRUAL_START_PERIOD` (the go-live month) is set, never back-crediting earlier months;
`year-end` on 1 January opens the new year's policy (HR's if published, else a copy of last
year's), credits December and carries EL forward in full; expiry notices are not scheduled.
If the year-end log shows a policy refusal, fix the policy (it must not expire EL) and run
`run-once year-end`.
Pending encashment (EL above 60) is marked by HR Admins in the Leave page or chat; it is not
a scheduled job and Nucleus makes no payment. Switch a job off with `SCHEDULER_<JOB>_ENABLED=false` in
`deploy/api.env` and `$DC up -d --no-build scheduler`; stop all scheduled work with
`$DC stop scheduler`.

**Stuck notifications** (events in `processing` for more than 15 minutes are requeued
automatically unless they reached the attempt limit):

```bash
$DC exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "
  SELECT status, count(*), min(last_attempt_at) FROM nc_leave_outbox
  WHERE status IN ('"'"'pending'"'"','"'"'processing'"'"','"'"'failed'"'"') GROUP BY status"'
```

After fixing the cause of a `failed` event: `$DC run --rm --no-deps scheduler python -m
services.leave.commands requeue-outbox --outbox-id <id>`.

## 8. Failure response

| Symptom | Where to look | What to do |
| --- | --- | --- |
| Site down / certificate error | `$DC ps`, `$DC logs caddy` | DNS and ports 80/443; `caddy_data` volume intact; `$DC up -d --no-build caddy` |
| API calls return 503 quickly | `$DC logs caddy` ("no upstreams available"), `/readyz` | the database is unreachable: `$DC ps postgres`, `$DC logs postgres`, disk space |
| API calls return 502 | `$DC ps api`, `$DC logs api` | api stopped or restarting; see "restarting repeatedly" |
| API calls return 500 | `$DC logs api` (error with traceback and path) | match by time and path (the client's `x-request-id` is not in log lines yet); clients only see a generic message |
| Sign-in fails for everyone | `$DC logs web api` | `NEXTAUTH_SECRET`/`NEXTAUTH_URL`; web image built for the wrong `NEXT_PUBLIC_API_URL`; API 429s (rate limit) |
| `migrate` exited non-zero | `$DC ps -a migrate`, `$DC logs migrate` | api/scheduler were not started with the new image; fix or roll back `API_VERSION`; restore the backup only if the database was changed partially |
| Scheduler job failures | `$DC logs scheduler \| grep failed` | error type is logged; retried after 15 min; run `run-once <job>` after fixing |
| Notifications not appearing | stuck-outbox query (section 7) | is `scheduler` running? `failed` rows need a requeue |
| A service keeps restarting | `$DC ps` (restart count via `docker inspect -f '{{.RestartCount}}' <container>`), `$DC logs --tail 100 <service>` | a production settings error is printed at startup (named, without values): fix `deploy/*.env` and `$DC up -d --no-build`; if it started after an update, roll back the version |
| Disk filling up | `df -h /`, `docker system df -v`, `du -sh /var/backups/nucleus` | prune old images (`docker image prune`, never volumes), apply backup retention |

Volume usage:

```bash
docker system df -v | grep -E "VOLUME NAME|nucleus_"
$DC exec -T api du -sh /var/lib/nucleus/files
```

## 9. Monitoring: current state and next steps

Available now: container health status (`api` `/healthz`, `web`, `postgres`), Caddy's
readiness check on `/readyz`, job logs from the scheduler, API error logs with tracebacks
(request ids are returned to clients but not yet written to log lines), `docker compose ps`
restart counts, and verified backups.

Missing (recommended, smallest first):

1. **External uptime check** on `https://<site>/login` and `/api/auth/providers` with alerts
   (any uptime service or CloudWatch Synthetics once on AWS).
2. **Alert on backup failure**: have cron email or post the `backup.log` tail when
   `backup.sh` exits non-zero.
3. **Central logs and disk alarms**: CloudWatch agent (logs + disk/memory metrics) once on AWS.
4. Request ids in log lines, JSON logs, error tracking (e.g. Sentry) and AI usage metrics (audit H-09).
