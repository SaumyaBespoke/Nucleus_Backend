# Deployment Guide

## Database Setup

### For Local Development:

Start the development database from the repository root:

```powershell
docker compose -f compose.dev.yml up -d
```

Copy `.env.example` to `.env` first. `compose.dev.yml` creates the `nucleus` database from `POSTGRES_DB` and stores it in a Docker volume. The API runs on the host and connects through `DATABASE_URL` at `localhost`.

### For Production/Deployment:

#### Option 1: Create Database Manually

Connect to your PostgreSQL server and create the database:

```sql
CREATE DATABASE nucleus;
```

#### Option 2: Using Environment Variables

Set the `DATABASE_URL` environment variable with your production database connection string:

```bash
export DATABASE_URL="postgresql://username:password@host:port/nucleus"
```

#### Option 3: Platform-Specific Instructions

**Heroku:**

1. Add PostgreSQL addon: `heroku addons:create heroku-postgresql:hobby-dev`
2. Heroku automatically sets `DATABASE_URL` environment variable
3. The database will be created automatically

**AWS RDS:**

1. Create RDS PostgreSQL instance
2. Set `DATABASE_URL` environment variable:
   ```
   DATABASE_URL="postgresql://username:password@your-rds-endpoint:5432/nucleus"
   ```
3. Connect to RDS and create database:
   ```sql
   CREATE DATABASE nucleus;
   ```

**Docker:**

Local development uses `compose.dev.yml` for PostgreSQL only. Set `DATABASE_URL` in `.env` to `localhost` and the port in `POSTGRES_PORT`. Do not put a real password in Compose or in this document. A production host supplies its own `DATABASE_URL`; this Compose file is not a production deployment.

**Railway/Render/Fly.io:**

1. Add PostgreSQL service
2. The platform will provide `DATABASE_URL` automatically
3. Make sure to create the database if it's not auto-created

## Environment Variables

Create a `.env` file (for local) or set these in your deployment platform:

```env
DATABASE_URL=postgresql://username:password@host:port/nucleus
JWT_SECRET=your-secret-key-change-in-production
JWT_ALGORITHM=HS256
JWT_EXP_MINUTES=30
```

## Database schema

Alembic owns schema changes. Starting the API does not create, alter, or drop tables.

This repository does not contain a deployment pipeline. Before starting a new application version, run migrations explicitly from the repository root with `DATABASE_URL` pointing at the target database:

```bash
python -m alembic upgrade head
```

`python -m alembic upgrade head` applies only revisions that the target database has not recorded. Run it on a new or reset database before the API starts. A database already stamped at revision `6653aefa3eac` already has the initial schema, so that command does not run the initial migration again. Do not downgrade a database that already contains application data.

Revision `20261121_23` (unified in-app notifications) extends `nc_notification` for payroll and employee_details producers. Its **downgrade is destructive**: it deletes non-LMS notification rows and every row with `outbox_id IS NULL`. If that inbox data must be recovered after a downgrade, restore from a pre-downgrade database backup. Prefer `alembic upgrade head` only; do not run `alembic downgrade` against a shared or production database that already holds notification history.

Revision `20261209_32` (policy document storage) adds `storage_provider`, `storage_object_id`, `file_size` and `file_checksum_sha256` to `nc_policy_version` and makes `content` nullable. It is additive: existing versions keep their bytes in `content` and are marked `storage_provider = 'database'`; nothing is copied or moved. It runs in one transaction and takes a brief lock on `nc_policy_version` only. Its downgrade refuses while any version is stored only in Google Drive or AWS S3 (the `content` NOT NULL step fails and the transaction rolls back); do not downgrade a database that holds such versions. Upload storage is configured with `DOCUMENT_STORAGE_PROVIDER`, `GOOGLE_DRIVE_POLICY_UPLOAD_FOLDER_ID` and the `AWS_S3_*` settings in `.env.example`; with no cloud provider configured, uploads stay in the database as before.

There is no automatic migration step in this repository. Whatever starts the application in production has to run the command above as a separate step first.

Leave revisions `e7a1c4b89f20`, `b7e2c91a4d08`, and `c3a91e7b4d20` are included in `head`. `c3a91e7b4d20` sets earned leave to 24 days and removes unused casual and sick type rows. It stops, without deleting history, when a casual or sick balance, request, or ledger row already exists. Do not run the upgrade against a shared database until that revision has been reviewed.

## Monthly earned-leave accrual

The API does not accrue leave when it starts. After the database is at `head`, schedule one process:

```bash
python -m workers.leave_monthly_accrual
```

Run it once after each month ends, with `DATABASE_URL` pointed at that database. Each run credits every missing month from January 2026 through the month that just ended, 2 days per month. A month already credited is not credited again, so a missed February and March are both posted by the next successful run. The run does not credit the month that is still in progress. An employee who joined during the year is credited from the joining month, and a last working date before a month ends skips that month. Year-end, expiry notices, approval reminders, and the notification worker stay separate commands, documented in `LEAVE_MANAGEMENT_PROJECT_ROADMAP.md`.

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
proxy, run uvicorn with `--proxy-headers --forwarded-allow-ips=<proxy address>` so the source
address is the real client, not the proxy.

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
