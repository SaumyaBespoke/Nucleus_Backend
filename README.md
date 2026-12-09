# Nucleus HRMS Backend

FastAPI and PostgreSQL backend for Nucleus HRMS.

## Local prerequisites

- Python 3.12
- Docker Desktop
- Git

PostgreSQL does not need to be installed directly. The development database runs in Docker, and the API runs on the host.

## First-time setup on Windows

Run these commands from the repository root in PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` and replace the example PostgreSQL password and JWT secret. The password in `POSTGRES_PASSWORD` must match the password inside `DATABASE_URL`.

Start Docker Desktop, then run these commands from the repository root:

```powershell
docker compose -f compose.dev.yml up -d
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

`compose.dev.yml` reads `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, and `POSTGRES_PORT` from `.env`. The database port is published on `127.0.0.1` only.

Alembic owns schema changes. The API does not create tables when it starts. `alembic upgrade head` applies revisions that the target database has not recorded. On a new database this creates the schema. A database already stamped at revision `6653aefa3eac` already has that initial schema, so the command does not run the initial migration again.

## Local URLs

- API health check: <http://127.0.0.1:8000/>
- Swagger API documentation: <http://127.0.0.1:8000/docs>
- OpenAPI JSON: <http://127.0.0.1:8000/openapi.json>
- ReDoc: <http://127.0.0.1:8000/redoc>

## Everyday startup

After the first-time setup, start PostgreSQL and the API:

```powershell
docker compose -f compose.dev.yml up -d
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000 --reload
```

Run `.\.venv\Scripts\python.exe -m alembic upgrade head` before the API when the database is new, the volume was reset, or new migration files have been added. That command does not reapply a revision the database has already recorded. Do not downgrade a database that contains application data, and do not stamp `6653aefa3eac` again on a database that already has it.

Stop the API with `Ctrl+C`. Stop PostgreSQL with:

```powershell
docker compose -f compose.dev.yml down
```

The database is stored in the Docker volume `nucleus_postgres_data` and remains available after `docker compose -f compose.dev.yml down`. `docker compose -f compose.dev.yml down -v` deletes the local PostgreSQL volume and all data stored in it.

## Configuration

The application and the development database read these values from `.env` (see `.env.example` for the full template):

- `DATABASE_URL`, `JWT_SECRET`, `JWT_ALGORITHM`, `JWT_EXP_MINUTES`, `DATA_ENCRYPTION_KEY`
- Compose DB: `POSTGRES_DB`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_PORT`
- Unified AI: `AI_MODEL_PROVIDER` plus the selected provider key/model
- Optional HR policy Drive: `GOOGLE_DRIVE_POLICY_FOLDER_ID`, `GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE`
- Payslip delivery reads private Google Drive or S3 PDFs. See [Employee payslip delivery](#employee-payslip-delivery) for configuration.

There is one unified AI assistant (`/api/1.0/ai/*`). There is no standalone Payslip AI.

`.env` is ignored by Git. Commit `.env.example`, and keep real credentials and secrets out of Git.

## Troubleshooting

### Docker connection fails

Start Docker Desktop and wait until the Docker engine is running:

```powershell
docker info
```

### Compose reports a missing variable

`compose.dev.yml` refuses to start when `POSTGRES_DB`, `POSTGRES_USER`, or `POSTGRES_PASSWORD` is missing. Copy `.env.example` to `.env` and set those values.

### Port 5432 is already in use

Change `POSTGRES_PORT` in `.env`, and update the port in `DATABASE_URL` to match.

### Port 8000 is already in use

Run Uvicorn on another port:

```powershell
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8001 --reload
```

### Reset the local database

`docker compose -f compose.dev.yml down -v` deletes the local PostgreSQL volume and all data stored in it.

```powershell
docker compose -f compose.dev.yml down -v
docker compose -f compose.dev.yml up -d
.\.venv\Scripts\python.exe -m alembic upgrade head
```

The reset leaves an empty database. Apply migrations before starting the API. Startup will not create the tables.

## Leave operations

Leave is part of this API. The supported category is earned leave: 24 days a year, credited as 2 days after each month ends. Casual leave and sick leave are not accepted. Version 1 is effective on 1 January 2026.

The API does not accrue leave, send email, or apply migrations when it starts. Earned Leave follows the HR policy effective 1 September 2026: 2 days a month (joining and leaving months pro rata), a 60-day maximum with the excess tracked as pending encashment (marked as encashed by HR Admins; Nucleus makes no payment), no expiry, and daily 11:00 IST approval reminders after 2 days. The scheduler's `accrual` job runs from the go-live month set in `LEAVE_ACCRUAL_START_PERIOD` and never credits a month twice; see `DEPLOYMENT.md`, "Scheduled jobs". Architecture, authorization, the remaining operator commands, and the decisions still awaiting confirmation are in `LEAVE_MANAGEMENT_PROJECT_ROADMAP.md`.

## Tests

Leave tests use `TEST_DATABASE_URL` and refuse to run unless that URL names `nucleus_alembic_scratch`. They do not use `DATABASE_URL`.

```powershell
.\.venv\Scripts\python.exe -m pytest tests/leave --ignore=tests/leave/test_migration.py -q --tb=line
```

`tests/leave/test_migration.py` creates and drops the disposable database `nucleus_phase13_migration`. Run it only when that disposable database is acceptable. It does not open `nucleus`.

The assistant's PostgreSQL tests (`tests/test_ai_*_postgres.py`: single-use confirmations, conversation memory, leave and employment mutations) use `PAYROLL_VALIDATION_DATABASE_URL` and refuse to run unless that URL names `nucleus_payroll_validation`, migrated to `head`. Without it they report setup errors instead of running. Create that database once, then:

```powershell
$env:DATABASE_URL = "<url of nucleus_payroll_validation>"; .\.venv\Scripts\python.exe -m alembic upgrade head; Remove-Item Env:DATABASE_URL
$env:PAYROLL_VALIDATION_DATABASE_URL = "<url of nucleus_payroll_validation>"
.\.venv\Scripts\python.exe -m pytest tests/test_ai_confirmation_postgres.py tests/test_ai_conversation_memory_postgres.py tests/test_ai_employee_mutation_postgres.py tests/test_ai_leave_mutation_postgres.py tests/test_ai_recent_conversations_postgres.py -q
```

## Employee payslip delivery

The external payslip process uploads the final PDF to private storage before
registering it in PostgreSQL. The app only serves registered Drive or S3 PDFs to their owner. Legacy local records are retained in PostgreSQL and excluded from employee and assistant retrieval.

| `nc_payslip` column | Registration value |
| --- | --- |
| `payslip_code` | A new UUID |
| `job_code` | The recipient's `nc_user.user_id` |
| `pay_period` | The month as `YYYY-MM` |
| `lifecycle_status` | `published` once the file is ready |
| `version` | Start at 1 and increase for each replacement |
| `payslip_storage_provider` | `google_drive` or `s3` |
| `payslip_drive_file_id` | Drive file ID for Drive rows |
| `payslip_s3_object_key` | Object key in the configured bucket for S3 rows |

Leave the unused locator columns, including `payslip_file_path`, null. Each row only needs document delivery metadata.
Serialize registrations per employee and month. Use a new immutable file for a
replacement and increment the version. PostgreSQL adds one private inbox
notification when each cloud payslip or replacement becomes available. Replaying
the same registration does not send another notification. To revoke access for a month, withdraw all published versions for
that employee and month in one transaction, so older versions cannot reappear.

Give the backend service account read access to the Drive PDFs. For S3, set
`PAYSLIP_S3_BUCKET` and optionally `PAYSLIP_S3_REGION`, and give the backend AWS
identity `s3:GetObject` on the payslip objects. The S3 reader accepts PDFs up to
20 MiB. Apply the latest Alembic migration before starting this version.

### Retiring the legacy payroll schema

Revision `20261207_30` deletes legacy payroll financial records. Before applying
it, confirm the retention decision, take a verified pre-cleanup backup, and
check that external consumers use the registration contract above. Existing
payslip owners, file locators and shared application tables are preserved.
Legacy Payroll Admin accounts become Employee accounts. Any independent team
management permissions continue to come from reporting relationships.

## CI and container images

GitHub Actions (`.github/workflows/ci.yml`) runs the tests against a throwaway PostgreSQL and
builds the Docker image on every pull request and push to `main`. Pushes to `main` and `vX.Y.Z`
tags also publish `ghcr.io/bespoketechnology-co/nucleus-api`. Deployment stays manual. Details,
tagging, releases and rollback: `DEPLOYMENT.md`, "CI/CD and container images".

## Production operations

- [`DEPLOYMENT.md`](DEPLOYMENT.md): configuration, Docker images, production Compose, scheduled jobs, CI/CD.
- [`deploy/RUNBOOK.md`](deploy/RUNBOOK.md): first deployment, updates, rollback, logs and failure response.
- [`deploy/BACKUP_AND_RESTORE.md`](deploy/BACKUP_AND_RESTORE.md): backups, restore and the restore drill.
