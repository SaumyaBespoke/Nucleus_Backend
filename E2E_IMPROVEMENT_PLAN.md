# End-to-End Improvement Plan

This document captures a practical, architecture-first roadmap to improve reliability, security, and maintainability of the Nucleus Backend.

## 1) Goals

- Stabilize critical APIs so core HR flows do not fail at runtime.
- Improve security posture (secrets, auth boundaries, uploads).
- Establish predictable API contracts for frontend and integrations.
- Introduce scalable engineering foundations (migrations, service layer, tests, observability).

## 2) Current Risk Summary

### Critical risks

- Runtime failures in some endpoints due to model/session/type mismatches.
- Inconsistent or weak error handling that may leak internals.
- Default/fallback secrets and credentials patterns that should not exist in production.

### High-impact quality risks

- Mixed response shapes and ad-hoc ORM serialization.
- Inconsistent role checks and authorization semantics.
- File upload handling not hardened enough for production.

## 3) End-to-End Architecture Direction

### API Layer (FastAPI routers)

- Keep routers thin: validation, auth dependencies, service invocation, response mapping only.
- Use `response_model` for every endpoint.
- Standardize route naming and status codes:
  - `POST /resource` create
  - `GET /resource/{id}` fetch
  - `PUT/PATCH /resource/{id}` update
  - `DELETE /resource/{id}` remove/soft-delete

### Service Layer

- Add domain services per bounded area:
  - `services/leaves_service.py`
  - `services/referral_service.py`
  - `services/job_service.py`
  - `services/payroll_service.py`
- Move business rules out of routers:
  - role-aware policy checks
  - state transitions
  - cross-table consistency checks
  - transaction boundaries

### Data Layer

- Keep SQLAlchemy models clean and consistent with schemas.
- Add missing PKs/constraints/indexes where needed.
- Use Alembic migrations (replace runtime `create_all` patterns).

### Security Layer

- No default DB/JWT secrets in code.
- Fail fast on missing required environment variables.
- Centralize role checks via reusable dependencies.
- Avoid exposing raw exception strings in API responses.

## 4) Prioritized Remediation Roadmap

## Phase 1: Correctness and Runtime Stability (Week 1)

### Scope

- Fix leave module correctness (`endpoints/leaves.py`, `models/leaves.py`).
- Fix job details endpoint/model/schema mismatches.
- Fix update/assignment bugs (for example tuple assignment mistakes).
- Resolve any rebase/conflict artifacts left in endpoints.

### Deliverables

- Core APIs execute without 500s for valid requests.
- Schema and model field types align.
- Unit tests for create/update/read in leaves and job details.

### Exit criteria

- Happy-path and invalid-path tests pass for leaves and job details.
- No unresolved conflict markers or temporary code paths.

## Phase 2: Security and API Contract Hardening (Week 2)

### Scope

- Remove hardcoded defaults for secrets and DB credentials.
- Add central exception handling middleware/handlers.
- Define response DTOs for all high-traffic endpoints.
- Normalize auth checks and role guard dependencies.

### Deliverables

- Stable error response format.
- Typed response models for key endpoints.
- Consistent role enforcement.

### Exit criteria

- Secret scan passes (no credentials in repo).
- API responses validated against DTOs in tests.

## Phase 3: Platform Reliability and Maintainability (Week 3)

### Scope

- Introduce Alembic migrations and baseline migration.
- Add upload hardening (size, MIME, extension, path safety).
- Add logging/correlation IDs and basic metrics.
- Add service-layer refactor for top business domains.

### Deliverables

- Migration workflow documented and used in CI/deploy.
- Upload endpoint constraints enforced.
- Structured logs for request tracing.

### Exit criteria

- Fresh environment setup uses migrations only.
- Upload misuse test cases are blocked correctly.

## Phase 4: Performance and Developer Experience (Week 4)

### Scope

- Add pagination/filtering for list endpoints.
- Optimize heavy joins and add missing DB indexes.
- Add pre-commit checks (lint, format, type check).
- Expand integration tests around auth + DB transactions.

### Deliverables

- Lower latency for list/reporting endpoints.
- Predictable code quality gates before merge.

### Exit criteria

- Performance baseline documented and improved for key paths.
- CI consistently green with quality checks.

## 5) Concrete Technical Recommendations

### A) Response and error standardization

- Introduce a shared response envelope only where useful; avoid wrapping everything if not needed.
- For errors, return stable fields:
  - `code`
  - `message`
  - `details` (optional, non-sensitive)

### B) Authorization policy design

- Add dependency helpers:
  - `require_admin`
  - `require_recruiter_or_admin`
  - `require_employee_self_or_admin`
- Keep JWT payload usage consistent (`member_id` as primary identity).

### C) Upload safety

- Validate:
  - max size
  - accepted MIME types
  - extension and magic bytes
- Store generated filenames only, never trust user filename.
- Keep uploads outside source tree or move to object storage.

### D) Payslip rendering pipeline

- Keep template and rendering utility decoupled from endpoint logic.
- Persist generated file metadata if payslip download/audit is required.
- Add test snapshots for template rendering consistency.

### E) Database evolution

- Add Alembic baseline from current schema.
- Use explicit constraint names for safer diffs.
- Add indexes for frequent filters (`job_id`, `employee_code`, `created_at`, status fields).

## 6) Testing Strategy

### Unit tests

- Service-layer tests for business rules:
  - leave balance updates
  - referral status transitions
  - payroll field calculations

### Integration tests

- Endpoint tests with DB transaction rollback fixtures.
- Auth tests per role boundary.
- File upload tests for valid/invalid cases.

### Contract tests

- Validate response DTO structures for key endpoints.
- Ensure backward compatibility for frontend-critical APIs.

## 7) CI/CD Quality Gates

- Lint + format + type check on every PR.
- Unit and integration test stages.
- Migration check:
  - migration files exist for model changes
  - migrations apply cleanly on a fresh DB

Suggested gates:

- `ruff` (lint/format or `black` + `isort` if preferred)
- `basedpyright` or `mypy`
- `pytest -q`

## 8) Operational Readiness

- Add structured logging with request ID.
- Add health endpoints:
  - liveness
  - readiness (DB connectivity)
- Add basic rate limiting for sensitive endpoints.
- Add backup/restore and migration rollback runbook.

## 9) Suggested PR Plan

### PR-1 (stability)

- Leaves + job details + known correctness bugs.

### PR-2 (security/contracts)

- Secrets, error handling, response DTOs, auth guards.

### PR-3 (platform)

- Alembic, upload hardening, service extraction.

### PR-4 (quality/perf)

- Indexes, pagination, CI quality gates, expanded tests.

## 10) Definition of Done (Program Level)

- No critical runtime failures in core HR flows.
- No hardcoded credentials/secrets in codebase.
- All key endpoints have explicit response models and tests.
- Migrations are the only schema change mechanism.
- CI gates enforce code quality and contract integrity.

