# Deployment Guide

Operations documents: [`deploy/RUNBOOK.md`](deploy/RUNBOOK.md) (first deployment, updates,
rollback, logs, failures) and [`deploy/BACKUP_AND_RESTORE.md`](deploy/BACKUP_AND_RESTORE.md)
(backups, restore, restore drill). This file describes the configuration they rely on.

## Database Setup

### For Local Development:

Start the development database from the repository root:

```powershell
docker compose -f compose.dev.yml up -d
```

Copy `.env.example` to `.env` first. `compose.dev.yml` creates the `nucleus` database from `POSTGRES_DB` and stores it in a Docker volume. The API runs on the host and connects through `DATABASE_URL` at `localhost`.

### For Production

Production runs the Docker Compose stack in `deploy/` with PostgreSQL in a container and a
persistent volume (see "Production Docker Compose"); moving to AWS RDS later only changes
`DATABASE_URL` (see "Moving the database to AWS RDS later"). The day-to-day procedures are in
[`deploy/RUNBOOK.md`](deploy/RUNBOOK.md) and backups in
[`deploy/BACKUP_AND_RESTORE.md`](deploy/BACKUP_AND_RESTORE.md).

## Environment Variables

`.env.example` lists every setting, marked `[required]`, `[production]` or `[optional]`.
Locally, copy it to `.env`. In production, set them in the server environment.

**Never commit production secrets, and never bake them into a Docker image** (no `COPY .env`,
no `ENV JWT_SECRET=...`, no service-account JSON in the image). Pass them at run time and
mount credential files read-only.

### Production (`APP_ENV=production`)

With `APP_ENV=production` the API **refuses to start** until these are safe. The error names
each problem setting and never prints a value:

| Setting | Rule |
| --- | --- |
| `DATABASE_URL` | Required (any environment). Add `DB_SSLMODE=require` (or `verify-full` with `DB_SSLROOTCERT`) for a remote database. |
| `JWT_SECRET` | Required; at least 32 bytes; not a placeholder such as the `.env.example` value. |
| `CORS_ALLOW_ORIGINS` | Required; the production frontend origin(s), e.g. `https://hr.example.com`. Each entry is scheme, host and optional port only: no path, no `*`. A list containing only `localhost`/`127.0.0.1` is refused. |
| `FILE_STORAGE_ROOT` | Required; an absolute path on a persistent, backed-up volume. Holds employee photos and documents, job descriptions and resumes. |
| `API_DOCS_ENABLED` | Optional. Unset in production means `/docs`, `/redoc` and `/openapi.json` are **off** (404). Set `true` only if they must be reachable, ideally not on the public internet. Development keeps them on. |

Generate a JWT secret:

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Changing `JWT_SECRET` signs everyone out (existing tokens stop verifying).

Configure CORS for the eventual frontend domain, for example:

```env
APP_ENV=production
CORS_ALLOW_ORIGINS=https://hr.example.com
```

`/healthz` and `/readyz` are not affected by `API_DOCS_ENABLED` and need no login.

### Uploaded files (`FILE_STORAGE_ROOT`)

Employee photos and documents, job descriptions and referral resumes are written to
`FILE_STORAGE_ROOT` (default `<repository>/uploads`):

```
<FILE_STORAGE_ROOT>/employees/<employee_code>/photo/      profile photographs
<FILE_STORAGE_ROOT>/employees/<employee_code>/documents/  employee documents
<FILE_STORAGE_ROOT>/JD/<job_id>.pdf                       job descriptions (PDF, 10 MB)
<FILE_STORAGE_ROOT>/resumes/<ref_id>.pdf                  referral resumes (PDF, 10 MB)
```

- Mount a persistent volume there and include it in backups together with the database:
  the database rows point at these files.
- The API creates the folders at startup and refuses to start if the directory is not
  writable, so a missing mount is caught immediately.
- Database references are unchanged and portable (`uploads/employees/...` means "under
  `FILE_STORAGE_ROOT`"). Files written earlier under `<repository>/uploads` are still found
  there; to move them, copy `uploads/` into the new root, keeping the folder structure.
  Job descriptions and resumes were previously written to `./JD` and `./resumes` in the
  directory the API was started from: copy those folders into the root as `JD/` and `resumes/`.
- HR policies and payslips are not stored here; they keep using Google Drive or S3.

### Phase 3 settings to review at deployment

- `DB_POOL_SIZE` / `DB_MAX_OVERFLOW`: keep `(pool + overflow) x processes` below the
  database's connection limit (also counting the outbox scheduler and maintenance).
- `DB_SSLMODE` / `DB_SSLROOTCERT`: required in practice once the database is remote (for example RDS).
- `DB_STATEMENT_TIMEOUT_MS`: off by default; set only after confirming migrations and reports fit.
- `AI_MODEL_TIMEOUT_SECONDS`, `AI_MODEL_MAX_RETRIES`, `AI_TURN_DEADLINE_SECONDS`,
  `AI_MAX_CONCURRENT_TURNS`: the container/proxy stop and request timeouts must exceed the
  60-second turn deadline.
- `RATE_LIMIT_*`: in memory per process (see below).
- `WEB_CONCURRENCY=1` and `FORWARDED_ALLOW_IPS=<proxy address>` (read by uvicorn).

### One API worker for the initial deployment

Login and chat rate limits are counted **in memory, per process**. With several uvicorn
workers (`WEB_CONCURRENCY` > 1) or several API containers, each process keeps its own counts
and the effective limits multiply. The initial deployment therefore runs **exactly one API
worker in one container**. Scaling out needs a shared store (for example Redis) behind
`services/rate_limit.RateLimitBackend` first.

## Backend Docker image

`Dockerfile` builds the API image; `.dockerignore` keeps `.env` files, credentials, uploads,
database dumps, tests and editor files out of the build context. PostgreSQL, the reverse
proxy and the leave scheduler run as separate containers (see "Production Docker Compose").

**What the image contains**

- Base `python:3.12.16-slim-trixie`, pinned by digest. Dependencies from `requirements.txt`
  are installed into `/opt/venv` in a build stage; only the virtual environment and the
  application folders (`alembic`, `endpoints`, `models`, `schemas`, `services`, `utils`,
  `workers` and the root modules) are copied into the final image.
- Runs as the unprivileged user `nucleus` (uid/gid **10001**). Code is owned by root and
  read-only to that user; the only writable path is `/var/lib/nucleus/files`.
- Defaults (not secrets): `APP_ENV=production`, `FILE_STORAGE_ROOT=/var/lib/nucleus/files`,
  `WEB_CONCURRENCY=1`, `FORWARDED_ALLOW_IPS=127.0.0.1`.
- Command: `uvicorn main:app --host 0.0.0.0 --port 8000 --workers 1 --proxy-headers
  --timeout-graceful-shutdown 75`. No `--reload`; exactly one worker.

### Build

```bash
docker build -t nucleus-api:<version> .
```

Tag each build with a version (for example the Git commit) so a release can be rolled back
by running the previous tag.

### Provide configuration at run time

Nothing environment-specific is baked into the image. Keep production values in a file that
is **outside the repository**, readable only by the deploying user (`chmod 600`), and never
committed or copied into an image:

```bash
# /etc/nucleus/api.env  (example names only; use real values on the server)
DATABASE_URL=postgresql+psycopg2://nucleus:<password>@<db-host>:5432/nucleus
JWT_SECRET=<output of: python -c "import secrets; print(secrets.token_urlsafe(48))">
CORS_ALLOW_ORIGINS=https://hr.example.com
DATA_ENCRYPTION_KEY=<Fernet key>
OPENAI_API_KEY=<key>
FORWARDED_ALLOW_IPS=<reverse proxy address>
DB_SSLMODE=require            # once the database is remote (RDS)
```

Pass it with `--env-file`. Credential files (Google service-account JSON) are mounted
read-only and referenced by path, for example
`-v /etc/nucleus/drive.json:/run/secrets/drive.json:ro` with
`GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE=/run/secrets/drive.json`. On AWS, S3 access should come
from the EC2 instance role rather than access keys.

With `APP_ENV=production` the container exits at startup, naming each unsafe setting, if
`JWT_SECRET`, `CORS_ALLOW_ORIGINS`, `FILE_STORAGE_ROOT`, `WEB_CONCURRENCY` or
`FORWARDED_ALLOW_IPS` is missing or unsafe (see "Production" above).

### Persistent storage

This section and "Run" show a single `docker run` for testing the image. Production uses
Docker Compose, whose volume is `nucleus_files` (see "Production Docker Compose").

Mount a volume at `FILE_STORAGE_ROOT` (`/var/lib/nucleus/files`). A named volume takes the
image's ownership (uid 10001) automatically:

```bash
docker volume create nucleus-files
```

For a host directory instead, give it to uid 10001 first:
`sudo mkdir -p /srv/nucleus/files && sudo chown 10001:10001 /srv/nucleus/files`.
Without a volume, uploaded files are lost when the container is replaced. Back the volume up
together with the database.

### Run

```bash
docker run -d --name nucleus-api \
  --env-file /etc/nucleus/api.env \
  -v nucleus-files:/var/lib/nucleus/files \
  -p 127.0.0.1:8000:8000 \
  --stop-timeout 90 \
  --restart unless-stopped \
  nucleus-api:<version>
```

- Publish the port on `127.0.0.1` only; the reverse proxy is the public entry point.
- `--stop-timeout 90`: on stop, uvicorn stops accepting requests and waits up to 75 s for
  running ones; an AI chat turn can take up to 60 s (`AI_TURN_DEADLINE_SECONDS`). Docker's
  default of 10 s would cut those turns off. Compose will use `stop_grace_period: 90s`.
- Proxy timeouts for the API must also exceed 60 s.
- Migrations run separately with the same image, before the new version starts:
  `docker run --rm --env-file /etc/nucleus/api.env nucleus-api:<version> python -m alembic upgrade head`.
- The scheduler uses the same image with another command: `python -m workers.scheduler`
  (see "Scheduled jobs").

### Health checks

- **`/healthz`** (liveness): the image's `HEALTHCHECK` calls it every 30 s with Python's
  standard library (the slim image has no curl). It does not touch the database, so a
  database outage does not get the API restarted in a loop.
- **`/readyz`** (readiness): checks the database (`SELECT 1`, 3 s limit), returns 503 while
  it is unreachable. The production Compose file and the proxy will use it to decide when to
  send traffic.

```bash
curl -fsS http://127.0.0.1:8000/healthz     # {"status":"ok"}
curl -fsS http://127.0.0.1:8000/readyz      # {"status":"ready","checks":{"database":"ok"}}
docker inspect --format '{{.State.Health.Status}}' nucleus-api   # healthy
```

### Why one worker

Login and chat rate limits are counted in memory in each process. Several uvicorn workers
(or containers) would each keep their own counts and multiply the limits, so the image runs
exactly one worker and production refuses `WEB_CONCURRENCY` other than 1. Scale up the
instance size first; scaling out needs a shared rate-limit store (for example Redis).

### Logs, stop and remove

```bash
docker logs -f --tail 200 nucleus-api      # application and access logs (stdout/stderr)
docker stop nucleus-api                    # graceful stop (uses the 90 s stop timeout)
docker rm nucleus-api                      # removes the container only
```

Removing the container does **not** delete the `nucleus-files` volume. Never use
`docker rm -v`, `docker volume rm`, `docker volume prune` or `docker compose down -v` on a
server: those delete uploaded files.

## Production Docker Compose

`deploy/compose.prod.yml` runs the whole stack on one host (the EC2 instance). Everything is
built from the two repositories' Dockerfiles; there is no copy of application code.

### Checkout layout

The backend and frontend are separate repositories. Clone them side by side (same layout
locally and on the server, e.g. under `/opt/nucleus`):

```
/opt/nucleus/nucleus_upt_be/          backend; deploy/ holds compose.prod.yml, Caddyfile, settings
/opt/nucleus/nucleus_upt_fe/          frontend (build context ../../nucleus_upt_fe from deploy/)
```

A different frontend location is set with `FRONTEND_CONTEXT` in `deploy/.env`. Run all
commands from the backend repository root.

### Services

| Service | Image | Networks | Published | Notes |
| --- | --- | --- | --- | --- |
| `postgres` | `postgres:16.16-alpine` (pinned) | data | no | `pg_isready` health check; profile `db` |
| `migrate` | backend image | data, edge | no | `alembic upgrade head`, then exits |
| `api` | backend image | data, edge | no | one uvicorn worker; `/healthz` health check; 90 s stop grace |
| `scheduler` | backend image | data, edge | no | `python -m workers.scheduler`; one instance (see "Scheduled jobs") |
| `web` | frontend image | edge | no | Next.js standalone; NextAuth signs in via `http://api:8000` |
| `caddy` | `caddy:2.11.9-alpine` (pinned) | edge | 80, 443 (TCP+UDP) | the only entry point |

- `data` is an internal network (no route outside Docker); PostgreSQL is only on `data` and
  publishes no port. `edge` carries Caddy, the web app and the API, and gives outbound access
  (AI provider, Google, AWS). `migrate` and `scheduler` join `edge` only so that a remote
  (RDS) database is reachable.
- Caddy has a fixed address on `edge` (`CADDY_IP`); the API trusts `X-Forwarded-For` only
  from it (`FORWARDED_ALLOW_IPS`), so rate limits see real client addresses.
- Start order: `postgres` healthy, then `migrate` must exit successfully, then `api` and
  `scheduler`; `web` waits for a healthy `api`; `caddy` waits for both.

### Settings

| File (git-ignored) | Copied from | Used by | Contents |
| --- | --- | --- | --- |
| `deploy/.env` | `deploy/.env.example` | Compose itself | domain, ACME email, database name/user/password, image tag, build-time API URL |
| `deploy/api.env` | `deploy/api.env.example` | `api`, `migrate`, `scheduler` | `JWT_SECRET`, `DATA_ENCRYPTION_KEY`, AI keys, Drive/S3, pool/AI/rate-limit/outbox tunables |
| `deploy/web.env` | `deploy/web.env.example` | `web` | `NEXTAUTH_SECRET`, Google OAuth |
| `deploy/secrets/*` | n/a | `api` (read-only at `/run/nucleus-secrets`) | credential files (service-account JSON, RDS CA) |

`compose.prod.yml` sets the values that must not vary: `APP_ENV=production`,
`WEB_CONCURRENCY=1`, `FILE_STORAGE_ROOT=/var/lib/nucleus/files`, `FORWARDED_ALLOW_IPS`,
`API_INTERNAL_URL=http://api:8000`, `NEXTAUTH_URL=PUBLIC_URL`, `CORS_ALLOW_ORIGINS=PUBLIC_URL`
and `DATABASE_URL` (built from `POSTGRES_*` unless set in `deploy/.env`). The browser calls
the API on the same domain (`NEXT_PUBLIC_API_URL` defaults to `PUBLIC_URL`, embedded at
build time).

On the server: `chmod 600 deploy/.env deploy/api.env deploy/web.env`. These files and
`deploy/secrets/` are git-ignored and excluded from the backend build context
(`.dockerignore`); no secret is a build argument or part of an image.

### Deploy and update

```bash
cp deploy/.env.example deploy/.env          # then edit; likewise api.env and web.env
docker compose -f deploy/compose.prod.yml build
docker compose -f deploy/compose.prod.yml up -d --wait
docker compose -f deploy/compose.prod.yml ps
```

Updating: pull both repositories, set a new `NUCLEUS_VERSION`, `build`, then `up -d --wait`.
`up` re-runs `migrate` first (it applies only revisions the database lacks and never
downgrades); if it fails, the old `api` and `scheduler` keep running and the new ones are not
started. Take a database backup before every update that includes new migrations.
Restarts of `api` or `scheduler` (crash, host reboot) do not re-run migrations.

Logs: `docker compose -f deploy/compose.prod.yml logs -f --tail 200 api` (or `web`,
`scheduler`, `caddy`, `migrate`).

**Never run `down -v`, `docker volume rm` or `docker volume prune` on the server**: they
delete the database and uploaded files. `down` (without `-v`) and `up --force-recreate`
keep all volumes.

### HTTPS and routing (Caddy)

`deploy/Caddyfile`:

| Path | Goes to |
| --- | --- |
| `/api/1.0/*` | `api:8000` (every backend route) |
| `/api/auth/*` | `web:3000` (NextAuth) |
| `/healthz`, `/readyz`, `/docs`, `/redoc`, `/openapi.json` | 404 (internal only) |
| everything else | `web:3000` (Next.js pages and assets) |

- **Real domain:** `SITE_ADDRESS=hr.example.com` (no scheme). Caddy obtains and renews a
  Let's Encrypt certificate automatically and redirects HTTP to HTTPS. Requirements: a DNS
  A record pointing at the server's public IP, ports 80 and 443 open in the security group,
  and `ACME_EMAIL` set. Certificates are kept in the `caddy_data` volume.
- **Local testing:** `SITE_ADDRESS=http://localhost` (or `http://nucleus.localhost`),
  `CADDY_BIND=127.0.0.1` and other ports. This is plain HTTP and does not exercise
  certificates; real HTTPS can only be verified on the server with the real domain.
- Timeouts: API responses may take up to 90 s (longer than the 60 s AI turn deadline);
  request bodies up to 20 MB (largest upload is a 15 MB policy file); shutdown waits 75 s.
- Caddy checks `GET /readyz` on the API every 15 s and stops routing API requests while the
  database is unreachable (503 until it recovers).
- No streaming or WebSocket endpoints exist today; Caddy would pass them through unchanged.

### Persistent data

| Volume | Mounted at | Contents |
| --- | --- | --- |
| `nucleus_pgdata` | postgres `/var/lib/postgresql/data` | database |
| `nucleus_files` | api `/var/lib/nucleus/files` | employee photos and documents, `JD/`, `resumes/` |
| `nucleus_caddy_data` | caddy `/data` | TLS certificates, ACME account |
| `nucleus_caddy_config` | caddy `/config` | Caddy's saved configuration |

Volumes survive `down`, `up --force-recreate` and image updates. Back up the database and
the files volume together, because database rows point at the files: use `deploy/backup.sh`
and rehearse restores with `deploy/restore-drill.sh`, as described in
[`deploy/BACKUP_AND_RESTORE.md`](deploy/BACKUP_AND_RESTORE.md).

### Moving the database to AWS RDS later

The application only reads `DATABASE_URL`; no code refers to the `postgres` container.

1. Create an RDS PostgreSQL **16** instance (same major version as the container; Nucleus
   uses no extra PostgreSQL extensions, but check `\dx` on the source before moving).
2. Stop writers: `docker compose -f deploy/compose.prod.yml stop api scheduler`.
3. Back up the container database with `pg_dump -Fc` (above) and restore it into RDS with
   `pg_restore --no-owner -d <rds-url>`.
4. In `deploy/.env`: set `DATABASE_URL` to the RDS URL and remove `db` from
   `COMPOSE_PROFILES`. In `deploy/api.env`: `DB_SSLMODE=require` (or `verify-full` with the
   RDS CA bundle in `deploy/secrets/` and `DB_SSLROOTCERT`).
5. `docker compose -f deploy/compose.prod.yml up -d --wait`, check `/readyz` and sign-in.
   Keep the `nucleus_pgdata` volume until RDS has run correctly for a while.

### Scheduled jobs (`scheduler` service)

The `scheduler` container runs `python -m workers.scheduler`: one process, separate from the
API, using the same image, database and `deploy/api.env`. It is the only place scheduled work
runs; the API starts none. Run exactly one instance.

| Job | When (APP_TIMEZONE) | What it does | Default |
| --- | --- | --- | --- |
| `outbox` | every `LEAVE_OUTBOX_POLL_SECONDS` (15 s) | deliver due leave notifications (in-app; no email sender is configured) | on |
| `outbox-recovery` | every 10 min | return events stuck in `processing` for more than 15 min to `pending` | on |
| `approval-reminders` | daily at 11:00 | one in-app reminder per day to the assigned approver (manager, or HR Admins for HR-routed requests) for each request pending at least the policy's `approval_reminder_after_days` (2, set by migration `20261210_33`) | on |
| `accrual` | monthly on the 1st at 02:30 | `accrue-due --from-period <LEAVE_ACCRUAL_START_PERIOD>`: EL 2 days a month, joining/leaving month pro rata, never above 60 | on once `LEAVE_ACCRUAL_START_PERIOD` is set |
| `year-end` | 1 January at 00:30 | use HR's policy for the new year if published, otherwise copy last year's; credit December (if accrual is on); carry the whole EL balance forward; nothing expires (refuses if either policy would expire leave) | on |

Not scheduled, on purpose: **expiry notices** (EL does not expire), **encashment payments**
(HR Admins mark pending encashment as encashed in Nucleus; payment happens outside it) and
**policy sync** (stays a manual HR action).

**Earned Leave rules (HR policy effective 1 September 2026).** 24 days a year, 2 per month;
the joining and leaving months are pro rata (`2 x days employed / days in the month`,
rounded half-up to four decimals like every leave quantity); accrual never raises the EL
position above 60 and resumes below it; EL above 60 is *pending encashment*
(`max(0, position - 60)`, so it falls when leave is used). Accrual periods before
September 2026 keep the original rule. Every new-rule accrual decision is recorded in
`nc_leave_accrual_assessment` (credited or at the maximum), so a month is never credited
twice and a month decided at the maximum is not credited later.

**Time zone.** Job times and the dates passed to jobs use `APP_TIMEZONE` (IANA name, e.g.
`Asia/Kolkata`; set it in `deploy/api.env`). If it is unset or unknown, India Standard Time
(UTC+05:30) is used, the same convention as the assistant. Container clocks are UTC; that
does not matter because times are converted.

**Startup.** Only the two outbox jobs run right away. Daily and monthly jobs never run just
because the process started (no startup accrual or catch-up); they wait for their next time.
A missed run is covered by the next one: `accrue-due` credits every completed month that is
still missing, and reminders pick up every request whose reminder date has passed.

**No overlap.** Jobs run one at a time in the scheduler, and an interval job's next run is
counted from when the previous one finished. Each job also holds a PostgreSQL advisory lock
while it runs, so a second scheduler or a manual `run-once` of the same job is skipped (logged)
rather than run in parallel. The lock is released if the process dies.

**Failures.** A failed job is logged (job name, duration, error type; employee or event ids
where the command reports them, never names, emails or database values) and retried after
`SCHEDULER_RETRY_SECONDS` (900 s); interval jobs simply run again at their next interval.
Accrual and reminders commit one employee or item at a time, so a failure or interruption
never leaves half an employee's work; every job is idempotent and safe to repeat.

**Shutdown.** `SIGTERM` (what `docker compose stop` sends) and `SIGINT` both start a clean
shutdown: no new job starts, the outbox stops before claiming the next event, recovery stops
before the next event, and a running reminder or accrual batch finishes. The stop grace period
is 60 s. A process killed anyway between an outbox claim and its delivery leaves that event in
`processing`; `outbox-recovery` returns it to `pending` after 15 minutes, and delivery never
creates duplicate notifications (one per event and recipient).

**Outbox recovery limits.** Only events that are `processing`, claimed more than
`SCHEDULER_OUTBOX_STALE_MINUTES` (15) ago, not locked by an active delivery and below the
policy's maximum attempts (default 5) are requeued, through the existing `requeue-outbox`
logic. `failed` events (retries used up) and stuck events at the attempt limit are left for an
operator and reported in the log.

**Logs.**

```bash
docker compose -f deploy/compose.prod.yml logs -f --tail 200 scheduler
```

Each run logs `job <name> started` and `job <name> finished in <s>: <summary>; next <time>`
(or `failed ... retry at ...`). `python -m workers.scheduler list` shows the jobs, schedules
and which are enabled.

**Run one job manually** (under the same lock, also for jobs that are switched off):

```bash
docker compose -f deploy/compose.prod.yml run --rm --no-deps scheduler python -m workers.scheduler run-once approval-reminders
docker compose -f deploy/compose.prod.yml run --rm --no-deps scheduler python -m workers.scheduler run-once outbox-recovery
```

The individual leave commands remain available, e.g.
`... run --rm --no-deps scheduler python -m services.leave.commands requeue-outbox --outbox-id <id>`
for an event at the attempt limit or `failed`, after fixing the cause.

**After an interrupted job.** Nothing to clean up: re-run it with `run-once` or wait for the
next scheduled run. For outbox events, check `status = 'processing'` rows older than 15
minutes in `nc_leave_outbox`; recovery handles them unless they are at the attempt limit.

**Switching jobs off.** Set `SCHEDULER_<JOB>_ENABLED=false` in `deploy/api.env`
(`OUTBOX`, `OUTBOX_RECOVERY`, `APPROVAL_REMINDERS`, `ACCRUAL`, `YEAR_END`) and run
`docker compose -f deploy/compose.prod.yml up -d scheduler`. To stop all scheduled work:
`docker compose -f deploy/compose.prod.yml stop scheduler` (notifications then wait in the
outbox and are delivered when it starts again).

**Turning on monthly accrual (go-live).** Set `LEAVE_ACCRUAL_START_PERIOD=YYYY-MM` in
`deploy/api.env` to the month in which accrual starts (e.g. `2026-12`) and recreate the
scheduler. Only months from that one onward are credited automatically, on the 1st after
each month ends; earlier months are never back-credited (opening balances are entered by HR
as adjustments). Without the setting the job stays off, and the manual
`python -m workers.leave_monthly_accrual` refuses to run. Before go-live: enter opening
balances.

**Year-end.** On 1 January at 00:30 the job (1) uses the new year's policy if HR has already
published it, otherwise opens it as an exact copy of the previous year's approved rules
(the previous version is closed on 31 December, recorded as system-created; nothing is
overwritten); (2) credits December if accrual is on, so it is not added to a closed year;
(3) carries the previous year's EL forward in full. Every step is idempotent (re-running
creates no second policy and no second carry). If either policy would expire leave, the job
stops before carrying anything and logs why. Pending encashment is not reduced at year end.
Days released after year-end from a request of the closed year (a pending request rejected or
cancelled in January, or an approved one cancelled or reversed by HR) are carried into the
first open leave year straight away (`late-carry` ledger keys), so they are never expired.

**Encashment.** HR Admins see employees above 60 days under Leave → *Pending EL encashment*
(or ask Nucleus) and mark days as encashed after confirming. That writes `encashment`
ledger rows and an immutable `nc_leave_encashment` history row; Nucleus does not calculate
or make payments. APIs: `GET /api/1.0/leaves/encashment` (own),
`GET /api/1.0/leaves/encashments`, `GET|POST /api/1.0/leaves/encashments/{job_code}` (HR Admin).

## CI/CD and container images

GitHub Actions runs one workflow per repository (`.github/workflows/ci.yml`). Nothing is
deployed automatically: production updates stay manual until the AWS hosting and its
credentials have been reviewed.

### What runs when

| Event | Backend (`nucleus_be`) | Frontend (`nucleus_fen`) |
| --- | --- | --- |
| Pull request (any branch) | tests, Docker build | Vitest, TypeScript, ESLint (report), production build, Docker build |
| Push to `main` | the same + publish `nucleus-api:sha-<commit>` | the same + publish `nucleus-web:sha-<commit>` |
| Push tag `vX.Y.Z` | the same + publish `nucleus-api:vX.Y.Z` | the same + publish `nucleus-web:vX.Y.Z` |

Images are published only after every check of that run has passed, and only for pushes to
`main` and version tags, never for pull requests (whose code is not trusted with the
registry token).

**Backend checks.** Python 3.12 (as in the image), `pip install -r requirements.txt`, then the
whole pytest suite against a throwaway PostgreSQL 16 service container: the job creates
`nucleus_alembic_scratch` and `nucleus_payroll_validation`, migrates the application and
payroll-validation databases with `alembic upgrade head`, and runs `python -m pytest`. That
includes the production-settings, file-storage, scheduler, leave, AI and security tests.
`JWT_SECRET` and `DATA_ENCRYPTION_KEY` are generated per run and masked; the CI database
password is a fixed throwaway value for that container only. The Docker job builds the image,
checks it runs as uid 10001 and contains no `.env`, `.git`, `tests` or `deploy` files.
No linter is configured for the backend yet.

**Frontend checks.** Node 26, `npm ci`, `npx vitest run`, `npx tsc --noEmit`, ESLint and
`npm run build` with the placeholder API URL `https://api.ci.example.invalid`, then the Docker
build (checks: non-root user, no `.env`/`.git`/tests, API URL embedded). ESLint currently
reports existing errors, so that step is shown as a warning and does not fail the run; make it
blocking (remove `continue-on-error`) once they are fixed.

### Image names and tags

| Image | Built from |
| --- | --- |
| `ghcr.io/bespoketechnology-co/nucleus-api` | `nucleus_be` `Dockerfile` (context: repository root) |
| `ghcr.io/bespoketechnology-co/nucleus-web` | `nucleus_fen` `Dockerfile` (context: repository root) |

- `sha-<first 12 hex of the commit>`: every push to `main`. Immutable: an existing commit tag is
  never rebuilt.
- `vX.Y.Z` (or `vX.Y.Z-rc.N`): a Git tag pushed to the repository. It points at the same image
  as that commit's `sha-` tag (built first if missing). The workflow fails instead of
  overwriting an existing release tag.
- There is no `latest` tag; deployments always name an exact version.
- No secrets are build arguments or image contents. The only build argument is the
  frontend's public `NEXT_PUBLIC_API_URL`, taken from the frontend repository's Actions
  **variable** `NEXT_PUBLIC_API_URL` (publishing fails if it is not set). A frontend image is
  therefore tied to one public address; a different address needs a different build.

### Creating a release

Each repository is released separately, with the same version number when they ship together:

```bash
git checkout main && git pull
git tag -a v1.0.0 -m "Nucleus 1.0.0"
git push origin v1.0.0          # in nucleus_be and in nucleus_fen
```

Wait for both `ci` runs to finish (Actions tab). The versions deployed together are recorded in
the server's `deploy/.env` (`API_VERSION`, `WEB_VERSION`). If only one side changes, release
only that repository and keep the other version as it is. API changes that the current
frontend cannot use must be released backend-first (or together).

### One-time GitHub setup (repository/organization admin)

1. **Actions permissions** (both repositories, Settings > Actions > General): allow GitHub
   Actions, and keep "Workflow permissions" at read-only; the publish job asks for
   `packages: write` itself.
2. **Frontend variable**: Settings > Secrets and variables > Actions > **Variables** >
   `NEXT_PUBLIC_API_URL` = the production URL (e.g. `https://hr.example.com`).
3. **Package visibility**: after the first publish, check both packages under the
   organization's Packages tab are **private**, and that each is linked to its repository
   (the images carry `org.opencontainers.image.source`). Publishing never makes them public.
4. Optional: protect `main` (require the `ci` checks before merging) and restrict who can push
   `v*` tags (tag protection / rulesets).

### Pulling images on the server

Create a GitHub **fine-grained or classic personal access token with only `read:packages`**
for a dedicated machine user (or a member's account), and log in once on the server:

```bash
docker login ghcr.io -u <github-user>    # paste the token when prompted; never put it in files under git
```

Docker stores the credential in `~/.docker/config.json` of the deploying user (protect that
account). Then set in `deploy/.env`:

```env
API_IMAGE=ghcr.io/bespoketechnology-co/nucleus-api
API_VERSION=v1.0.0
WEB_IMAGE=ghcr.io/bespoketechnology-co/nucleus-web
WEB_VERSION=v1.0.0
```

Without these, Compose keeps building `nucleus-api:<NUCLEUS_VERSION>` and
`nucleus-web:<NUCLEUS_VERSION>` locally, exactly as before.

### Manual deployment (until automation is approved)

```bash
cd /opt/nucleus/nucleus_upt_be && git pull                 # compose file, Caddyfile, docs
# back up first: bash deploy/backup.sh  (see deploy/BACKUP_AND_RESTORE.md)
# edit deploy/.env: API_VERSION / WEB_VERSION
docker compose -f deploy/compose.prod.yml pull api web migrate scheduler
docker compose -f deploy/compose.prod.yml up -d --no-build --wait
docker compose -f deploy/compose.prod.yml ps
```

`up` runs the `migrate` service first (Alembic `upgrade head`), and only starts the new `api`
and `scheduler` after it succeeds; `web` and `caddy` follow their health checks. Check
`/login`, sign-in and the logs afterwards.

**Roll back** by setting the previous `API_VERSION` / `WEB_VERSION` in `deploy/.env` and running
the same `pull` and `up -d --no-build --wait`. Migrations are not reversed automatically: if
the release you are leaving added migrations, the older image runs against the newer schema
(Nucleus migrations are additive, but check the release notes), or restore the pre-release
database backup. Never run `alembic downgrade` on production without a reviewed plan.

Still manual by design: creating AWS resources, server access, `docker login`, editing
`deploy/.env`, running the commands above and verifying the result.

## Database schema

Alembic owns schema changes. Starting the API does not create, alter, or drop tables.

This repository does not contain a deployment pipeline. Before starting a new application version, run migrations explicitly from the repository root with `DATABASE_URL` pointing at the target database:

```bash
python -m alembic upgrade head
```

`python -m alembic upgrade head` applies only revisions that the target database has not recorded. Run it on a new or reset database before the API starts. A database already stamped at revision `6653aefa3eac` already has the initial schema, so that command does not run the initial migration again. Do not downgrade a database that already contains application data.

Revision `20261121_23` (unified in-app notifications) extends `nc_notification` for payroll and employee_details producers. Its **downgrade is destructive**: it deletes non-LMS notification rows and every row with `outbox_id IS NULL`. If that inbox data must be recovered after a downgrade, restore from a pre-downgrade database backup. Prefer `alembic upgrade head` only; do not run `alembic downgrade` against a shared or production database that already holds notification history.

Revision `20261209_32` (policy document storage) adds `storage_provider`, `storage_object_id`, `file_size` and `file_checksum_sha256` to `nc_policy_version` and makes `content` nullable. It is additive: existing versions keep their bytes in `content` and are marked `storage_provider = 'database'`; nothing is copied or moved. It runs in one transaction and takes a brief lock on `nc_policy_version` only. Its downgrade refuses while any version is stored only in Google Drive or AWS S3 (the `content` NOT NULL step fails and the transaction rolls back); do not downgrade a database that holds such versions. Upload storage is configured with `DOCUMENT_STORAGE_PROVIDER`, `GOOGLE_DRIVE_POLICY_UPLOAD_FOLDER_ID` and the `AWS_S3_*` settings in `.env.example`; with no cloud provider configured, uploads stay in the database as before.

With Docker Compose, the `migrate` service runs this command before the API starts (see "Production Docker Compose"). Anything else that starts the application in production has to run it as a separate step first.

Leave revisions `e7a1c4b89f20`, `b7e2c91a4d08`, and `c3a91e7b4d20` are included in `head`. `c3a91e7b4d20` sets earned leave to 24 days and removes unused casual and sick type rows. It stops, without deleting history, when a casual or sick balance, request, or ledger row already exists. Do not run the upgrade against a shared database until that revision has been reviewed.

## Monthly earned-leave accrual

The API does not accrue leave when it starts. With Docker Compose the scheduler's `accrual` job runs it monthly from `LEAVE_ACCRUAL_START_PERIOD` (see "Scheduled jobs"). Outside Docker Compose, run this command once after each month ends (`--from-period` limits it to the go-live month onward):

```bash
python -m workers.leave_monthly_accrual
```

Run it once after each month ends, with `DATABASE_URL` pointed at that database. Each run credits every missing month from January 2026 through the month that just ended, 2 days per month. A month already credited is not credited again, so a missed February and March are both posted by the next successful run. The run does not credit the month that is still in progress. From September 2026 the joining and leaving months are credited pro rata and credits stop at the 60-day maximum; earlier periods keep the original rule (a joining month in full, a last working date before month-end skips the month). Year-end, expiry notices, approval reminders, and the notification worker stay separate commands, documented in `LEAVE_MANAGEMENT_PROJECT_ROADMAP.md`.

Email delivery is not configured. The outbox worker writes in-app notifications and skips email until a sender is supplied to that worker. No SMTP host, port, or credential is read from the environment.

Optional policy-document settings, both required before the Drive routes can read a file:

- `GOOGLE_DRIVE_POLICY_FOLDER_ID`
- `GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE`

## Unified AI assistant

The unified assistant stores conversations, messages, and single-use confirmation hashes in PostgreSQL (Alembic revisions `20261120_20` and `20261120_21`, included in `head`). The assistant checks the signed-in employee’s payslip availability through `/api/1.0/ai/chat`. The employee PDF endpoints fetch documents from private Drive or S3 storage.

Before applying migrations on a shared database:

1. Confirm `DATABASE_URL` points at the intended database.
2. `alembic current` and verify the database name.
3. Take a backup, then `alembic upgrade head` only after approval.
4. Smoke-test `/api/1.0/ai/conversations`, `/api/1.0/ai/chat`, and `/api/1.0/ai/confirmations/consume`.

Required AI environment variables (values are secrets; keep them out of source control):

- `AI_MODEL_PROVIDER` (`openai` default, or `anthropic` / `google`)
- Matching provider key and model name (`OPENAI_API_KEY` + `OPENAI_MODEL`, or Anthropic/Google equivalents)

The API process must reach the same database that holds these AI tables. No separate confirmation worker is required; consume runs in the request transaction.

## Runtime settings (production readiness phase 3)

**Health checks.** `GET /healthz` returns 200 while the process runs; it checks nothing else,
so a database outage never makes the orchestrator restart a healthy API. `GET /readyz` returns
200 when the database answers `SELECT 1` within 3 seconds and 503 otherwise, with no error
detail (the cause is logged). Both are outside `/api/1.0` and need no login. Point the load
balancer's readiness check at `/readyz` and the liveness check at `/healthz`.

**Database pool.** The engine tests connections before use (`pool_pre_ping`) and recycles them
after 30 minutes. Pool size, overflow, waits and timeouts come from the `DB_*` settings in
`.env.example`. Keep `(DB_POOL_SIZE + DB_MAX_OVERFLOW) x processes x instances` below the
database's connection limit, leaving room for workers and maintenance. In production set
`DB_SSLMODE=require` (or `verify-full` with `DB_SSLROOTCERT`).

**Assistant requests.** A chat turn has a 60-second budget (`AI_TURN_DEADLINE_SECONDS`); each
model call is capped at the time left and `AI_MODEL_TIMEOUT_SECONDS`, with
`AI_MODEL_MAX_RETRIES` retries. The request's database connection is returned to the pool
before every model call, so waiting on the AI provider holds no connection. At most
`AI_MAX_CONCURRENT_TURNS` turns run at once per process; extra turns get 429.

**Rate limits.** Failed sign-ins are counted per email (5 per 15 minutes by default); further
wrong passwords get 429 with `Retry-After`. A correct password is always accepted and clears
the count, so nobody can lock an employee out by knowing their email. Unknown emails are
counted the same way, so the answers never show which accounts exist. Chat turns are limited per user (20 per minute, 400 per day). Counts are
**kept in memory per process and are not shared between workers or instances**. The initial
deployment assumes **one uvicorn worker per instance and one instance**; before scaling out,
add a shared store (for example Redis) behind `services/rate_limit.RateLimitBackend` or
enforce limits at the reverse proxy. Browser sign-ins reach the API from the NextAuth
server's address, so `RATE_LIMIT_LOGIN_SOURCE_LIMIT` must stay generous. Behind a reverse
proxy, set `FORWARDED_ALLOW_IPS=<proxy address>` (the Docker image runs uvicorn with
`--proxy-headers`) so the source address is the real client, not the proxy. Never `*`.

## Troubleshooting

### Error: "database nucleus does not exist"

**Solution:** Create the database first:

```sql
CREATE DATABASE nucleus;
```

### Error: "connection refused"

**Solution:**

- Check if PostgreSQL is running
- Verify the connection string (host, port, credentials)
- Check firewall/security group settings

### Error: "authentication failed"

**Solution:**

- Verify username and password in `DATABASE_URL`
- Check PostgreSQL user permissions

## Sign-in and security headers (audit H-12, H-13)

**Google sign-in.** Set `GOOGLE_OAUTH_CLIENT_IDS` in `deploy/api.env` to the OAuth web client id
the frontend uses (`GOOGLE_CLIENT_ID` in `deploy/web.env`), and optionally
`GOOGLE_OAUTH_ALLOWED_DOMAINS` to the company's Google Workspace domain(s). The frontend sends
only Google's signed ID token to `POST /api/1.0/userlogin/google`; the API verifies signature,
issuer, audience and `email_verified` (it needs outbound HTTPS to Google for the public keys),
maps the email (case-insensitive) to exactly one non-deleted Nucleus login and returns the same
token and role as password login. Unknown, ambiguous and deleted accounts all get the same 401;
no account is ever created. Without `GOOGLE_OAUTH_CLIENT_IDS`, Google sign-in is refused.
Register `https://<site>/api/auth/callback/google` as the redirect URI in the Google console.

**Security headers.** Caddy adds `X-Content-Type-Options: nosniff`,
`Referrer-Policy: strict-origin-when-cross-origin`, `X-Frame-Options: DENY`, a
`Permissions-Policy` that denies camera, microphone, location, payment and sensors, removes
`Server`/`X-Powered-By`, sets `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'`
on API responses and, on HTTPS only, `Strict-Transport-Security: max-age=31536000` (add
`includeSubDomains` or `preload` only after confirming every subdomain is HTTPS-only). Pages get
a nonce-based Content-Security-Policy from the web app; see the frontend README ("Security
headers and Content Security Policy") for the policy, its exceptions, report-only rollout
(`CSP_REPORT_ONLY=true` in `deploy/web.env`) and how to read violation reports.
