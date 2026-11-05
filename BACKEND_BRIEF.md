# Nucleus Backend Brief

This document gives a quick, text-based overview of the backend implementation, how it is structured, and how to run it.

## 1) Project Summary

Nucleus Backend is a FastAPI + SQLAlchemy service for HRMS workflows including:

- user authentication and authorization
- employee profile management
- contact and family details
- referral and job posting workflows
- compensation and payslip data
- project/client/job role mapping
- leave balance and leave request management

Primary API base path: `/api/1.0`

## 2) Tech Stack

- Python 3
- FastAPI
- SQLAlchemy ORM
- PostgreSQL
- Pydantic schemas
- JWT auth
- Playwright + Jinja2 (for payslip rendering utility scripts)

## 3) High-Level Architecture

- `main.py`
  - app bootstrap
  - router registration
  - lifecycle startup (`lifespan`) calls `init_db()`
  - centralized exception registration (`register_exception_handlers`)
- `database.py`
  - engine/session setup
  - ORM base and table init helper
  - JWT settings read from environment
- `security.py`
  - token creation/verification
  - bearer auth dependency
  - role enforcement helper
- `models/`
  - SQLAlchemy table models
- `schemas/`
  - request/response data contracts
- `endpoints/`
  - API route handlers grouped by domain
- `payslips/`
  - HTML template + CSS + rendering script for PDF generation

## 4) Domain Modules (Endpoints)

Current functional domains include:

- users: registration/login/auth
- employee profile
- contact info
- family details
- bank details
- compensation details
- job posting
- referral
- client and project
- job details / job role
- leaves
- payslip

## 5) Authentication and Access Control

- Auth uses JWT bearer tokens.
- `security.get_current_user` extracts `member_id` and related claims from token.
- `security.require_roles(current_user, db, allowed_access_levels)` enforces role-based access where applied.

## 6) Error Handling Strategy

Centralized handlers are registered via `error_handling.py` and cover:

- `HTTPException`
- request validation errors
- unhandled exceptions

Standardized error payload includes fields such as:

- `status`
- `code`
- `message`
- `path`
- `request_id`

## 7) Setup and Run (Local)

From repository root:

```bash
python3 -m venv fastapi-env
source fastapi-env/bin/activate
pip install -r requirements.txt
```

Required environment variables:

- `DATABASE_URL`
- `JWT_SECRET`
- optional:
  - `JWT_ALGORITHM` (default `HS256`)
  - `JWT_EXP_MINUTES` (default `30`)

Run server:

```bash
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

Health check:

- `GET /` -> `{"message": "FastAPI is working!"}`

## 8) Data and Persistence Notes

- ORM tables are initialized through `init_db()` startup flow.
- Existing implementation currently uses `Base.metadata.create_all(...)`.
- For production evolution and rollback safety, migration tooling (Alembic) is recommended.

## 9) Payslip Rendering Utility

Script: `payslips/render_payslip.py`

Supports:

- dummy mode (`--source dummy`)
- API mode (`--source api`) using bearer token and payslip endpoint payload

Outputs generated PDF/HTML files to `payslips/output/`.

## 10) Operational Observations

- API routes are versioned under `/api/1.0`.
- Centralized error handling is active.
- Some endpoints already use typed `response_model`; remaining modules can be further standardized.
- Security and schema consistency improvements are in progress and should continue phase-wise.

## 11) Suggested Next Technical Steps

- complete response model coverage for all endpoint modules
- reduce ad-hoc dict responses and direct ORM object returns
- move business logic into service layer
- add Alembic migrations
- expand automated tests for auth, validation, and critical workflows

## 12) Detailed Technical Notes

### 12.1 Request Lifecycle

1. HTTP request enters FastAPI app in `main.py`.
2. Global middleware (from centralized error handling) attaches/propagates `request_id`.
3. Route dependency resolution runs:
   - DB session via `get_db()`
   - JWT auth dependency via `security.get_current_user` (where configured)
4. Endpoint handler executes domain logic and DB operations.
5. If exception is raised:
   - `HTTPException` is normalized by centralized handler.
   - validation errors (`RequestValidationError`) become consistent 422 payloads.
   - unhandled exceptions are logged and converted to generic 500 payloads.
6. Response is returned with `x-request-id` header for traceability.

### 12.2 API Versioning and Route Composition

- Primary version prefix: `/api/1.0`
- Domain routers are mounted in `main.py` with FastAPI tags.
- Versioning strategy is path-based; for future compatibility, introduce `/api/2.0` and keep adapters for old clients.

### 12.3 Data Access Pattern

- SQLAlchemy session is per-request (`SessionLocal` yielded by `get_db()`).
- Typical pattern in endpoint:
  - query required entity
  - validate access/business rule
  - mutate state
  - `db.commit()`
  - optional `db.refresh(entity)`
- On exceptions, handlers often call `db.rollback()` before raising.

Recommended refinement:

- move query/mutation logic into service functions
- keep endpoints as orchestration only
- centralize transaction boundaries for multi-step writes

### 12.4 Model and Schema Contract

- `models/` define persistent SQLAlchemy entities.
- `schemas/` define API input/output contracts via Pydantic.
- Current direction is to enforce `response_model` on all key endpoints to:
  - prevent ORM leakage
  - stabilize frontend contracts
  - improve OpenAPI accuracy

Recommended contract policy:

- one request schema and one response schema per endpoint action
- avoid returning raw ORM objects or `__dict__` directly
- explicitly map datetime/UUID fields to JSON-safe representations

### 12.5 Authentication and Authorization Internals

- JWT settings:
  - `JWT_SECRET`
  - `JWT_ALGORITHM`
  - `JWT_EXP_MINUTES`
- `security.create_jwt_token(...)` issues token with claims.
- `security.verify_jwt_token(...)` validates and decodes token.
- `security.get_current_user` provides decoded claims for route dependencies.
- `security.require_roles(...)` validates caller access level from DB record.

Recommended hardening:

- keep JWT secret mandatory in all environments
- add token issuer/audience validation if integrating external identity providers
- standardize role constants (enum) instead of numeric literals across endpoints

### 12.6 Error Pipeline and Response Shape

Centralized error module enforces response consistency:

- common keys:
  - `status`
  - `code`
  - `message`
  - `path`
  - `request_id`
  - optional `details`

Benefits:

- easier frontend error handling
- lower risk of exposing internal tracebacks
- clearer incident debugging via request correlation

### 12.7 Payslip Rendering Technical Flow

`payslips/render_payslip.py` executes:

1. Parse CLI flags (`--source`, `--period`, `--token`, etc.).
2. Build template context:
   - dummy generator or
   - API payload transform
3. Render Jinja2 HTML from `payslips/templates/payslip.html`.
4. Convert to PDF via Playwright Chromium.
5. Write artifacts under `payslips/output/`.

Current implementation also supports embedded logo rendering and API-backed field mapping.

### 12.8 Configuration and Environment Model

Core env vars:

- `DATABASE_URL`
- `JWT_SECRET`
- `JWT_ALGORITHM` (optional)
- `JWT_EXP_MINUTES` (optional)
- for payslip API scripting: `PAYSLIP_BEARER_TOKEN` (optional helper)

Operational best practice:

- store secrets in deployment secret manager
- do not commit credentials to source or defaults
- validate required envs at startup (fail fast)

### 12.9 Persistence Evolution Strategy

Current boot path can create tables with `create_all`.
For production-grade schema evolution:

- adopt Alembic migrations
- generate revision files for model changes
- enforce migration application in CI/CD before app rollout

### 12.10 Testing Strategy (Technical)

- unit tests:
  - service logic
  - auth/role helper functions
- integration tests:
  - endpoint + DB session rollback fixtures
  - validation and permission scenarios
- contract tests:
  - response shape assertions for response models
- non-functional tests:
  - upload limits
  - query performance for list/report endpoints

### 12.11 Runtime and Deployment Topology

Typical deployment model:

- ASGI app (`uvicorn` workers behind reverse proxy/load balancer)
- PostgreSQL as primary datastore
- optional object storage for documents/payslips
- optional background worker for periodic payroll analytics/AI insights

Production recommendations:

- health/readiness endpoints
- structured logs and central log aggregation
- metrics and alerting on 5xx, latency, and DB saturation

