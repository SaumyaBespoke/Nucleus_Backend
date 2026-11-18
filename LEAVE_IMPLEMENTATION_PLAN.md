# Leave Management implementation plan

| Item | Value |
|---|---|
| Audit date | 2026-11-12 |
| Branch | `feature-leave-management` (`68dbc34`) |
| Design document | `LEAVE_DATABASE_DESIGN.md` |
| Design document requested by name | `LEAVE_DATABASE_DESIGN(2).md` |
| Scope | Planning and code audit only. Implementation has not started. |
| Source, migration, and database | Not modified by this plan. |

`LEAVE_DATABASE_DESIGN(2).md` is not in this repository. The only leave design document present is `LEAVE_DATABASE_DESIGN.md`. This plan treats that file as the approved design. Before implementation starts, confirm that this is the intended document. Do not reopen decisions that file already settles.

If a later copy appears under the `(2)` name and differs, stop and reconcile the documents before writing models or a migration.

## 1. What the codebase actually is

Verified by reading the current tree. There is no service layer, no test suite, no scheduler, no email sender, and no attendance or notification module.

| Area | Current fact |
|---|---|
| App entry | `main.py` mounts routers at `/api/1.0`. The lifespan does not create tables and does not run Alembic. |
| Database | `database.py` builds `engine`, `SessionLocal`, and `Base = declarative_base()`. `get_db` opens a session and closes it. It does not commit. Endpoints call `commit` and `rollback` themselves. |
| Auth | `security.get_current_user` returns the JWT payload. Leave code uses `member_id` as `nc_user.user_id`. `require_roles` checks integer `accessLevel` only. |
| Login labels | `endpoints/user.py` labels `accessLevel` 1 as user, 2 as recruiter, and every other value as admin. That is not an HR role. |
| Models | One class per table, class name equal to the table name, `Column` style, UUID primary keys defaulted with `uuid.uuid4`. `relationship()` is used only on job posting and referral. There is no `models/__init__.py`. |
| Alembic | `alembic/env.py` imports each model module, including `models.leaves`, and sets `target_metadata = Base.metadata`. The only revision is `alembic/versions/6653aefa3eac_initial_schema.py` with `down_revision = None`. |
| Dependencies | `requirements.txt` pins FastAPI 0.115.0, SQLAlchemy 2.0.36, Alembic 1.20.1, psycopg2-binary, PyJWT, Pydantic 2.9.2. It has no pytest, httpx, Celery, APScheduler, or mail library. |
| Tests | No project test files, no `pytest.ini`, no `conftest.py`. |
| Employee record | `models/employeeDetails.py` `nc_EmployeeDetails`. Primary key `job_code`. `user_id` is required and not unique. No reporting manager, joining date, or last working date. |
| Leave models | `models/leaves.py`. `nc_leave_balance.job_code` references `nc_user.user_id`. `nc_leave_request.job_code` references `nc_employee_details.job_code`. Quantities are integers. Status is an unconstrained integer. |
| Leave routes | `endpoints/leaves.py`, described in section 7. |

Reusable pieces:

- JWT authentication and `get_db`.
- The active-employee gate already used by `getLeavesCount`, `postApplyLeaves`, and `getLeaveHistory`: `user_id == member_id` and `deleted == False`, limit 2, 404 when none, 409 when more than one. A null `deleted` is not active.
- `error_handling.py` already turns `HTTPException` into a JSON error with `status`, `code`, `message`, `path`, and `request_id`.
- Alembic's explicit model imports. New leave modules must be imported the same way or autogenerate will not see them.
- `nc_user.emailID` as the optional email address. There is no sender behind it.

Missing pieces the design depends on, which this plan adds only inside the leave work:

- A `services/leave/` package. Other endpoints stay as they are.
- PostgreSQL partial unique indexes, stored generated columns, and `NUMERIC` checks. These are new to this codebase.
- A database-polling outbox worker and separate commands for accrual, upfront allocation, year-end, reminders, and expiry notices. Do not use FastAPI `BackgroundTasks`. Those tasks die with the process and are not the transactional outbox.
- A one-time HR reviewer bootstrap command. Do not map `accessLevel` to HR.
- A disposable PostgreSQL database for tests. Do not point tests at `nucleus`.

## 2. Implementation concerns that are not design changes

These are contradictions or gaps. The implementation follows the column rules in design section 4. It does not edit the design document.

| Concern | What to implement |
|---|---|
| Design section 5 indents `nc_leave_request.assigned_approver_user_id`, `submitted_by_user_id`, `hr_exception_by`, action, cancellation, transaction actor, notification recipient, and HR reviewer foreign keys under `nc_company_holiday.holiday_id`. Section 4 points those columns at `nc_user.user_id`. | Follow section 4. Only `supersedes_holiday_id` references `nc_company_holiday.holiday_id`. |
| Design section 4 and section 8 say `reservation_cycle` checks `= 1` and rejected requests are not reopened. Section 8 also says a later cycle may insert rows, and section 15 item 3 mentions a next cycle. | Enforce `reservation_cycle = 1`. Do not write a cycle-increment path. |
| Design section 16 says not to run the migration against `nucleus` until the design is approved. This plan treats the design as approved for implementation planning. | Approval of the design is not approval to upgrade `nucleus`. Upgrade only after the cutover release below, and only when an operator explicitly runs it. Verify upgrade and downgrade on a disposable database first. |
| Version 1 `effective_from` is not a calendar date in the design. Accrual selects the policy whose `effective_from` is 1 January of the leave year. | Safe default for the seed row: `effective_from = 2026-01-01`, `effective_to` null, `version_number = 1`. Confirm this date before writing the migration. If the first governed year should be 2027, the seed date changes and 2026 accrual must not run. |
| `submitted_at` is `TIMESTAMPTZ`. The retroactive window compares calendar dates. No company timezone exists in the code or the design. | Safe default: convert `submitted_at` to a date in UTC. Confirm a company timezone before changing that. Session `leave_date` values are already `DATE`. |
| `reporting_manager_user_id` and `last_working_date` have no writer in the current employee API. The design reads both and does not name the writer. | Safe default: only an active `nc_leave_hr_reviewer` may set them, through leave HR operations. Do not copy `nc_project.project_lead`. Do not let employee self-service set them. Confirm this writer before those endpoints are built. |
| No SMTP or other mail transport exists. | The worker still creates in-app rows. When `emailID` is null, or when no transport is configured, set outbox `email_status = 'skipped'` and do not fail the in-app item. A real sender waits until host, port, and credentials are confirmed. Do not add a mail package before that confirmation. |
| A worker that crashes after setting outbox `status = 'processing'` would leave a row the pending query never sees. The design does not define an automatic reclaim interval. | Do not invent one. Add an operator command that sets a named `processing` row back to `pending`. The row stays visible. Leave data is not reversed. |
| Bootstrap is one-time and refuses to run once any reviewer row exists. Deactivating the last active reviewer would leave HR operations with no recovery path. | The reviewer API refuses to deactivate the last active reviewer. A second bootstrap is not part of this plan. |
| Holiday `correction_reason` is required when `supersedes_holiday_id` is set. That rule is stated on the column, not as a named `CHECK` block. | Add the check in the model and the migration: both columns null, or both set. |

## 3. Model organisation

Keep the project pattern: table name as class name, `Column`, `database.Base`, explicit imports. Do not introduce a second declarative base. Do not rename `job_code`.

Replace the two classes in `models/leaves.py` at cutover. Until cutover, new modules exist but `main.py` and `alembic/env.py` do not import them, so the running application keeps the old classes. Importing old and new leave models in one process collides on `nc_leave_balance` and `nc_leave_request`.

At cutover, `models/leaves.py` becomes a registration module only. It imports the five modules below and defines no table. `alembic/env.py` can keep `import models.leaves`. That import is what puts all fifteen tables on `Base.metadata` for a later autogenerate comparison.

| File | Classes |
|---|---|
| `models/leave_policy.py` | `nc_leave_policy`, `nc_leave_type`, `nc_company_holiday` |
| `models/leave_balance.py` | `nc_leave_balance`, `nc_leave_balance_bucket` |
| `models/leave_request.py` | `nc_leave_request`, `nc_leave_request_day`, `nc_leave_request_action`, `nc_leave_cancellation`, `nc_leave_cancellation_day` |
| `models/leave_ledger.py` | `nc_leave_allocation`, `nc_leave_transaction` |
| `models/leave_notification.py` | `nc_leave_outbox`, `nc_notification`, `nc_leave_hr_reviewer` |
| `models/employeeDetails.py` | Add the three columns on `nc_EmployeeDetails` in the cutover phase, not before. |
| `models/leaves.py` | After cutover, import the five modules and stop defining the legacy classes. |

`relationship()` is optional for Alembic. Add it only for the navigations services use, with string targets so the files can import in any order:

- policy to types
- balance to buckets
- bucket `source_bucket` to itself
- request to days, actions, and cancellations
- day to allocations and to its cancellation day
- cancellation to cancellation days
- outbox to notifications

Do not add a collection on `nc_user` or `nc_EmployeeDetails` back to every leave row. Those models are used by unrelated endpoints. Foreign keys are enough.

### Shared model rules

- Primary keys: `UUID(as_uuid=True)`, `primary_key=True`, `default=uuid.uuid4`, `nullable=False`. No `server_default=gen_random_uuid()`.
- Foreign keys: `ondelete="NO ACTION"`. No cascade delete.
- Quantities: `Numeric(8, 4)`. SQLAlchemy returns `decimal.Decimal`. Never bind a `float`.
- Calendar: `Date`. Audit clocks: `DateTime(timezone=True)` with `server_default=func.now()` where the design says `DEFAULT now()`.
- Codes: `String` plus `CheckConstraint`. No PostgreSQL enum.
- Stored generated `available_quantity`: `Computed(sql_expression, persisted=True)`. Application code never writes it.
- Partial unique indexes: `Index(..., unique=True, postgresql_where=text(...))`. A plain `UniqueConstraint` cannot express the predicate.
- Hand-write the Alembic revision. Autogenerate is a later diff check against a disposable database, not the author of generated columns, partial indexes, or seed data.

The three employee columns, added to `nc_EmployeeDetails` only in the cutover phase:

| Column | SQLAlchemy | Mutable | Notes |
|---|---|---|---|
| `reporting_manager_user_id` | `UUID`, FK `nc_user.user_id`, nullable, indexed | Yes, by the HR operation | Not unique. It is a login, not an employee row. |
| `date_of_joining` | `Date`, nullable | Yes, by the HR verification operation | No server default. Null means accrual skips the employee. |
| `last_working_date` | `Date`, nullable | Yes, by the HR operation | Check: null, or joining date null, or `last_working_date >= date_of_joining`. |

## 4. Table-by-table model plan

Columns, checks, and index names are the ones in design sections 4 and 14. This section adds the class, file, keys, mutability, and PostgreSQL notes. Do not drop a check to make a test or an insert easier.

### `nc_leave_policy` — `nc_leave_policy` in `models/leave_policy.py`

| Item | Plan |
|---|---|
| Primary key | `leave_policy_id` |
| Foreign keys | `created_by` to `nc_user.user_id`, nullable |
| Relationships | One to many `nc_leave_type` |
| Constraints | `version_number` unique. `effective_to` null or `>= effective_from`. Year start month and day check `= 1`. `retroactive_window_days >= 0`. Reminder, max attempts, and backoff each null or `> 0`. Partial unique `uq_nc_leave_policy_one_current` on `(true)` where `effective_to IS NULL`. |
| Types | Integers and booleans as specified. `expiry_notice_lead_days` is PostgreSQL `JSONB`, nullable. |
| Immutable after insert | `leave_policy_id`, `version_number`, `effective_from`, weekend flags, `retroactive_window_days`, `created_by`, `created_at`. Once a version is the open year, entitlement lives on the type rows and is also immutable. |
| Mutable | `effective_to`, and only on the current row: `expiry_notice_lead_days`, `approval_reminder_after_days`, `outbox_max_attempts`, `outbox_backoff_seconds`. |
| Database notes | The partial unique index needs an expression. Write it in the migration with `CREATE UNIQUE INDEX ... ON nc_leave_policy ((true)) WHERE effective_to IS NULL`. |

### `nc_leave_type` — `nc_leave_type` in `models/leave_policy.py`

| Item | Plan |
|---|---|
| Primary key | `leave_type_id` |
| Foreign keys | `leave_policy_id` |
| Relationships | Many to one policy |
| Constraints | Unique `(leave_policy_id, type_code)`. `type_code IN ('CL','SL','EL')`. `annual_entitlement >= 0`. `credit_method IN ('upfront','monthly')`. `credit_timing IN ('year_start','month_end')`. Carry-cap check from the design. `is_paid = true`. |
| Types | `annual_entitlement` and `carry_forward_cap` are `Numeric(8, 4)`. |
| Immutable after insert | Every column. A rule change is a new policy version and three new type rows. |
| Mutable | None. |
| Database notes | Seed CL 7.0000 upfront, SL 7.0000 upfront, EL 16.0000 monthly with cap 30.0000. Do not store a monthly rate. |

### `nc_company_holiday` — `nc_company_holiday` in `models/leave_policy.py`

| Item | Plan |
|---|---|
| Primary key | `holiday_id` |
| Foreign keys | Self `supersedes_holiday_id`. `created_by` and `superseded_by` to `nc_user.user_id`. |
| Relationships | Optional self reference `supersedes`. |
| Constraints | Partial unique `uq_nc_company_holiday_current_date` on `holiday_date` where `is_current`. Check that `supersedes_holiday_id` and `correction_reason` are both null or both set. |
| Types | `holiday_date` is `Date`. Reason `String(500)`. |
| Immutable after insert | `holiday_id`, `holiday_date`, `holiday_name`, `supersedes_holiday_id`, `correction_reason`, `created_by`, `created_at`. |
| Mutable | On the row being replaced only: `is_current` set false, `superseded_at`, `superseded_by`. No delete. A date on or before today is never updated in place. The service uses the same correction insert for future dates so history stays one path. |
| Database notes | Self foreign key is created with the table. PostgreSQL allows it. |

### `nc_leave_balance` — `nc_leave_balance` in `models/leave_balance.py`

| Item | Plan |
|---|---|
| Primary key | `leave_balance_id` |
| Foreign keys | `job_code` to `nc_employee_details.job_code`. `leave_type_id` to `nc_leave_type.leave_type_id`. |
| Relationships | One to many buckets |
| Constraints | Unique `uq_nc_leave_balance_owner_year` on `(job_code, type_code, leave_year)`. `type_code IN ('CL','SL','EL')`. `leave_year >= 2000`. Every quantity `>= 0`. Covering check: `credited_quantity >= reserved + used + expired + transferred + written_off`. Index on `job_code`. |
| Types | All quantities `Numeric(8, 4)`. `available_quantity` is stored generated: credited minus reserved minus used minus expired minus transferred minus written off. |
| Immutable after insert | `leave_balance_id`, `job_code`, `leave_type_id`, `type_code`, `leave_year`. `leave_type_id` stays the type row that opened the year. |
| Mutable | The six component quantities and `updated_at`. `carried_in_quantity` increases when carry-forward-in posts. `available_quantity` is not written by the application. |
| Database notes | This is the row locked with `FOR UPDATE` at the start of every balance change for that employee, type, and year. |

### `nc_leave_balance_bucket` — `nc_leave_balance_bucket` in `models/leave_balance.py`

| Item | Plan |
|---|---|
| Primary key | `leave_balance_bucket_id` |
| Foreign keys | `leave_balance_id`, `job_code`, `leave_type_id`, and self `source_bucket_id`. |
| Relationships | Many to one balance. Optional `source_bucket`. |
| Constraints | Unique `idempotency_key`. Partial unique `uq_nc_leave_bucket_accrual_period` on `(job_code, type_code, leave_year, accrual_period)` where `accrual_period IS NOT NULL`. Covering check on `original_quantity`. Source check from the design, including `credit_date = make_date(leave_year, 1, 1)` for `carry_forward`. `original_quantity > 0`. FIFO index `(job_code, type_code, leave_year, credit_date, leave_balance_bucket_id)`. |
| Types | Quantities `Numeric(8, 4)`. `available_quantity` stored generated from `original_quantity` minus the five components. `source IN ('upfront','monthly_accrual','carry_forward','hr_adjustment')`. |
| Immutable after insert | Identity, source, `credit_date`, `accrual_period`, `original_quantity`, `source_bucket_id`, `source_credit_date`, `applied_cap_quantity`, `idempotency_key`, `created_at`, and the copied `job_code`, `leave_type_id`, `type_code`, `leave_year`. |
| Mutable | `reserved_quantity`, `used_quantity`, `expired_quantity`, `transferred_quantity`, `written_off_quantity`, `expiry_date` when year-end sets it, `expiry_processed_at`. |
| Database notes | `make_date` in a check is PostgreSQL-specific. SQLite cannot stand in for this table. |

### `nc_leave_request` — `nc_leave_request` in `models/leave_request.py`

| Item | Plan |
|---|---|
| Primary key | `leave_request_code` |
| Foreign keys | `job_code`, `leave_policy_id`, `leave_type_id`, `hr_exception_by`, `assigned_approver_user_id`, `submitted_by_user_id`, all as in section 4. |
| Relationships | Days, actions, cancellations |
| Constraints | Status, type, and `routed_to` checks. `end_date >= start_date`. Retroactive reason check. HR exception pair check. Route and approver check. `total_quantity > 0` and a multiple of 0.5. `EXTRACT(YEAR FROM start_date) = leave_year` and the same for `end_date`. `reservation_cycle = 1`. Indexes on `(job_code, status)` and `(assigned_approver_user_id, status)`. |
| Types | `total_quantity` is `Numeric(8, 4)`. Dates are `Date`. `submitted_at` and `decided_at` are timezone-aware. |
| Immutable after insert | Identity, employee, policy, type, year, reason, retroactive flags, route, snapshotted approver, submitter, `submitted_at`, `start_date`, `end_date`, `total_quantity`, `reservation_cycle`. |
| Mutable | `status`, `decided_at`. Status moves only from `pending` to `approved` or `rejected`, or to `cancelled` when every session is cancelled. A partial cancellation leaves `pending` or `approved` in place. |
| Database notes | The year check uses `EXTRACT`. Write it as SQL text in the check constraint. Decision uses `UPDATE ... WHERE status = 'pending'` and treats zero updated rows as already decided. |

### `nc_leave_request_day` — `nc_leave_request_day` in `models/leave_request.py`

| Item | Plan |
|---|---|
| Primary key | `leave_request_day_id` |
| Foreign keys | `leave_request_code`, `job_code` |
| Relationships | Allocations, optional cancellation day |
| Constraints | Unique `(leave_request_code, leave_date, session)`. Partial unique `uq_nc_leave_request_day_active_session` on `(job_code, leave_date, session)` where `blocks_calendar`. `session IN ('first_half','second_half')`. `quantity = 0.5000`. |
| Types | `quantity` `Numeric(8, 4)`, default `Decimal('0.5000')`. |
| Immutable after insert | Identity, request, `job_code`, `leave_date`, `session`, `quantity`, `created_at`. |
| Mutable | `blocks_calendar`, set false in the same transaction as rejection or cancellation of that session. |
| Database notes | There is no `1.0` row. A full day is two inserts. A unique violation rolls the whole request back. |

### `nc_leave_allocation` — `nc_leave_allocation` in `models/leave_ledger.py`

| Item | Plan |
|---|---|
| Primary key | `leave_allocation_id` |
| Foreign keys | `leave_request_day_id`, `leave_balance_bucket_id` |
| Relationships | Many to one day and bucket |
| Constraints | Unique `(leave_request_day_id, leave_balance_bucket_id, reservation_cycle)`. `reservation_cycle = 1`. `quantity > 0 AND quantity <= 0.5`. Indexes on bucket, and on `(leave_request_day_id, reservation_cycle)`. |
| Types | `quantity` `Numeric(8, 4)`. |
| Immutable after insert | The entire row. No update and no delete. |
| Mutable | None. |
| Database notes | The sum of quantities for one day and cycle 1 must equal `0.5000`. That is a service invariant checked before commit. It is not a single-row check. |

### `nc_leave_request_action` — `nc_leave_request_action` in `models/leave_request.py`

| Item | Plan |
|---|---|
| Primary key | `leave_request_action_id` |
| Foreign keys | `leave_request_code`, `actor_user_id` |
| Relationships | Many to one request |
| Constraints | `action_type IN ('submit','approve','reject','hr_reverse')`. `actor_kind IN ('employee','manager','hr')`. Reject and `hr_reverse` require a non-blank reason. Index `(leave_request_code, created_at)`. |
| Immutable after insert | The entire row. |
| Mutable | None. |
| Database notes | Managers have no action that edits dates. HR reversal inserts a row. It does not delete the earlier approve row. |

### `nc_leave_cancellation` — `nc_leave_cancellation` in `models/leave_request.py`

| Item | Plan |
|---|---|
| Primary key | `leave_cancellation_id` |
| Foreign keys | `leave_request_code`, `requested_by_user_id` |
| Relationships | Days |
| Constraints | `actor_kind IN ('employee','hr')`. `actor_kind = 'hr' OR is_after_start = false`. Reason not null. Index `(leave_request_code, created_at)`. |
| Immutable after insert | The entire row. |
| Mutable | None. |
| Database notes | There is no pending cancellation status. The insert is the cancellation. |

### `nc_leave_cancellation_day` — `nc_leave_cancellation_day` in `models/leave_request.py`

| Item | Plan |
|---|---|
| Primary key | `leave_cancellation_day_id` |
| Foreign keys | `leave_cancellation_id`, `leave_request_day_id` |
| Relationships | Many to one cancellation. One to one day. |
| Constraints | Unique `leave_request_day_id`. `quantity = 0.5000`. |
| Immutable after insert | The entire row. |
| Mutable | None. |
| Database notes | The unique day id is what stops a second restoration of the same session. |

### `nc_leave_transaction` — `nc_leave_transaction` in `models/leave_ledger.py`

| Item | Plan |
|---|---|
| Primary key | `leave_transaction_id` |
| Foreign keys | Employee, type, bucket, optional allocation, action, request, day, cancellation, cancellation day, self `reverses_transaction_id`, optional `actor_user_id`. |
| Relationships | Many to one bucket and allocation. Self reference for reversal. |
| Constraints | Actor kind check. At least one delta non-zero. `entry_type` in the eleven values from the design. Unique `idempotency_key`. Indexes on owner plus `created_at`, request, and bucket. |
| Types | Six deltas are `Numeric(8, 4)`, default 0. |
| Immutable after insert | The entire row. Corrections are new rows. |
| Mutable | None. No `updated_at`. |
| Database notes | Create this table after action, cancellation day, and allocation, because it references all three. The service writes the ledger row and the bucket and snapshot updates in the same transaction. |

Entry types and the delta signs are the table in design section 4. The service rejects a delta combination that does not match that table before insert. The database guarantees a non-zero delta, the idempotency key, and the actor pair. It does not re-check every entry-type sign. Tests must cover the sign rules.

### `nc_leave_outbox` — `nc_leave_outbox` in `models/leave_notification.py`

| Item | Plan |
|---|---|
| Primary key | `outbox_id` |
| Foreign keys | Optional `job_code`, `leave_request_code`, `leave_cancellation_id` |
| Relationships | One to many notifications |
| Constraints | `event_type` in the eight design values. Unique `idempotency_key`. Status `pending`, `processing`, `processed`, `failed`. Attempt counts `>= 0`. Email status null or `pending`, `sent`, `skipped`, `failed`. Index `ix_nc_leave_outbox_pending` on `(status, next_retry_at, created_at)`. |
| Types | `payload` is `JSONB`. |
| Immutable after insert | Identity, event type, idempotency key, foreign keys, `payload`, `created_at`. |
| Mutable | Processing fields only: `status`, `attempt_count`, `last_attempt_at`, `next_retry_at`, `last_error`, `email_status`, `email_attempt_count`, `processed_at`. |
| Database notes | The leave transaction inserts `status = 'pending'` and does not insert `nc_notification`. Retry columns never move onto the notification row. |

### `nc_notification` — `nc_notification` in `models/leave_notification.py`

| Item | Plan |
|---|---|
| Primary key | `notification_id` |
| Foreign keys | `outbox_id`, `recipient_user_id`, optional request and cancellation |
| Relationships | Many to one outbox |
| Constraints | `notification_type` uses the same check as `event_type`. Unique `(outbox_id, recipient_user_id)`. Index `(recipient_user_id, read_at, created_at)`. |
| Immutable after insert | Everything except `read_at`. |
| Mutable | `read_at` only. |
| Database notes | No delivery columns. The worker inserts this row after the leave transaction has committed, in the worker's own transaction. |

### `nc_leave_hr_reviewer` — `nc_leave_hr_reviewer` in `models/leave_notification.py`

| Item | Plan |
|---|---|
| Primary key | `user_id`, also a foreign key to `nc_user.user_id` |
| Foreign keys | `user_id`, optional `created_by` |
| Relationships | None required on `nc_user` |
| Constraints | Primary key. `is_active` not null, default true. |
| Immutable after insert | `user_id`, `created_by`, `created_at`. |
| Mutable | `is_active` only. Deactivation does not delete the row. |
| Database notes | The migration inserts nothing. Membership is not derived from `accessLevel`. |

## 5. Service layer

Add `services/leave/` and leave it unused by other domains. Endpoint functions stay thin: authenticate, call one service method, commit once, map errors.

A service method that changes leave data does not call `commit`. The caller owns the transaction. That caller is the endpoint for HTTP, and the command loop for accrual, year-end, and the worker. One employee accrual is one transaction. One outbox event is one worker transaction. A failure in one employee does not roll back another employee that already committed.

| Module | Responsibility | Does not |
|---|---|---|
| `services/leave/quantities.py` | `Decimal` context, `ROUND_HALF_UP` to four places, cumulative EL credit, CL/SL proration. | Touch the database. |
| `services/leave/calendar.py` | Weekend and holiday exclusion, session expansion, same-year check, retroactive gap in calendar days. | Reserve balance. |
| `services/leave/identity.py` | Active employee resolution, manager match, active HR reviewer check. | Grant HR from `accessLevel`. |
| `services/leave/policy_service.py` | Read the open policy, create the next 1 January version, update only the four operational columns, holiday corrections, joining date, last working date, reporting manager. | Recalculate posted buckets. |
| `services/leave/ledger.py` | Append a transaction row, apply its deltas to one bucket and the snapshot, enforce entry-type signs and idempotency. | Choose FIFO order. |
| `services/leave/balance_service.py` | Lock snapshot, lock buckets in FIFO order, split a `0.5000` session across buckets, write allocations. | Approve or notify by itself. |
| `services/leave/accrual_service.py` | Upfront CL/SL and month-end EL. Skip null joining dates. | Claw back CL/SL on departure. |
| `services/leave/year_end_service.py` | Expire available quantity, carry EL under the cap, set `expiry_processed_at`. | Expire or carry reserved quantity. |
| `services/leave/request_service.py` | Submit and cancel, including partial sessions. | Decide a request. |
| `services/leave/decision_service.py` | Approve, reject, HR override, HR reverse of an approval. | Reopen a rejection. |
| `services/leave/adjustment_service.py` | Positive and negative HR adjustments. | Reduce reserved or used quantity. |
| `services/leave/outbox_service.py` | Insert the outbox row in the caller's transaction. Worker claims, creates notifications, optional email, retry. | Insert `nc_notification` inside the leave transaction. |
| `services/leave/notification_service.py` | List the caller's in-app rows and set `read_at`. | Send email or approve leave. |
| `services/leave/report_service.py` | HR reads of balances, requests, and ledger lines. CSV through the standard library. | Add a warehouse or a new reporting product. |
| `services/leave/attendance_contract.py` | Read model of approved sessions: `job_code`, `leave_request_day_id`, `session`, `quantity`, dates. | Create an attendance table or wait for one. |
| `services/leave/commands.py` | CLI entry points for accrual, upfront, year-end, notices, reminders, worker, outbox requeue, and bootstrap. | Be mounted on the FastAPI app. |

### Transactions, locks, and idempotency

Every balance-changing operation uses one database transaction that contains all of the following that apply:

1. `SELECT` the snapshot `FOR UPDATE`.
2. `SELECT` the affected buckets `FOR UPDATE` ordered by `credit_date` ascending, then `leave_balance_bucket_id` ascending.
3. Bucket updates, snapshot updates, and ledger inserts.
4. Request, day, allocation, action, or cancellation inserts.
5. The outbox insert.

Rollback removes the leave change and the outbox row together. After commit, a worker failure leaves the leave change in place.

Lock order is always snapshot, then buckets in FIFO order, then session inserts. Two requests for the same employee serialise on the snapshot. The fixed bucket order avoids a deadlock between them. The outbox worker uses `FOR UPDATE SKIP LOCKED` on pending rows. Balance allocation does not use `SKIP LOCKED`, because skipping a bucket would allocate the wrong credit.

Idempotency keys are the ones in design sections 4, 11, and 12. A unique violation on a worker or scheduler retry means the row already exists and the command continues. A unique violation on a user submit is a 409 and a rollback. Approval is idempotent because the status update requires `status = 'pending'`. A second decision returns the current state and posts no second usage or release.

`IntegrityError` handling must inspect the constraint name. A session overlap, an idempotency collision, and a negative covering-check failure are different errors. Do not treat every integrity error as success.

## 6. API plan

Prefix remains `/api/1.0`. New paths sit under `/leaves` and `/notifications`. Schemas live in `schemas/leave_requests.py`, `schemas/leave_hr.py`, and `schemas/notifications.py`. Quantities are Pydantic `Decimal`, not `float` and not `int`.

The five current routes are removed in the cutover phase. They cannot be kept as wrappers.

| Current route | Why it cannot survive |
|---|---|
| `POST /createLeaves` | Seeds integer Casual 7, Sick 7, Earned Leave 15. It checks an employee `job_code` and then inserts `nc_user.user_id` into the balance foreign key. Accrual replaces it. Access levels 2 and 3 are not HR. |
| `GET /getLeavesCount` | Returns integer `leave_per_year`, `carry_forward`, `leave_used`, and integer status. The new snapshot is decimal and has reserved, expired, transferred, and written-off quantities. It also reads balances by login id. |
| `POST /getApplyLeaves` | Accepts an integer count and a 50-character comment. It stores `project_lead` as `approvedBy` and does not reserve balance. |
| `GET /getLeaveHistory` | Returns integer `leave_count` and integer status. |
| `POST /updateLeaves` | Any access level 1, 2, or 3 can set status 2 or 0. It does not move balance. Any string other than `"Approve"` rejects. |

Response models `CreateLeavesResponse`, `ApplyLeavesResponse`, `LeaveHistoryResponse`, `LeavesCountResponse`, and `UpdateLeavesResponse` are removed with those routes.

### Employee

All of these use `identity.resolve_active_employee`. Zero active rows is 404. More than one is 409.

| Method and path | Purpose | Input | Output | Service | Validation and errors |
|---|---|---|---|---|---|
| `GET /leaves/balances` | Current year snapshots for the resolved employee. | Optional `leave_year`. Default the UTC year of today. | `type_code`, display name, credited, reserved, used, expired, transferred, written off, carried in, available. All decimals. | `balance_service` read | 404, 409. Empty list when nothing has been allocated. |
| `POST /leaves/requests` | Apply. Reserve on submit. | `type_code`, `start_date`, `end_date`, `portion` of `full`, `first_half`, or `second_half`, optional reason. | Request id, status `pending`, sessions, `total_quantity`, `routed_to`. | `request_service` | 422 on a cross-year range, weekend-only range, holiday-only range, unknown type, or non-half portion. 409 on overlap or insufficient available balance. 422 when the gap is eight days or more. That case uses the HR exception route. Retroactive within seven days requires reason. |
| `GET /leaves/requests` | Own history. | Optional year and status. | Headers plus sessions and status. | `request_service` read | 404, 409. |
| `GET /leaves/requests/{leave_request_code}` | One request, its sessions, actions, and cancellations. | Path id. | Detail. | `request_service` read | 404 when the request is missing or belongs to another employee. |
| `POST /leaves/requests/{leave_request_code}/cancellations` | Cancel pending or approved sessions. | `session_ids`, reason. | Cancellation id and the sessions released or restored. | `request_service` | Employee only before `start_date`, and only for own pending or approved sessions. 409 when a session was already cancelled. 403 after the start date. Partial cancellation does not cancel the header until every session is cancelled. |

### Manager

| Method and path | Purpose | Permission | Input | Output | Service | Errors |
|---|---|---|---|---|---|---|
| `GET /leaves/approvals` | Pending requests whose snapshotted approver is the caller. | `assigned_approver_user_id` equals the caller. Not an access level. | Optional status, default `pending`. | Request summaries. | `decision_service` | Empty list when none. |
| `POST /leaves/requests/{id}/decision` | Approve or reject the whole request. | Caller is the snapshotted approver and the request is `pending`. | `decision` of `approve` or `reject`. Comment optional. Reason required on reject. | New status. | `decision_service` | 403 when the caller is not the approver. 409 when the status is no longer `pending`, returning the current status and posting nothing. |

Managers cannot edit dates, cancel a single session, or act on a request routed to HR.

### HR

Every route below requires an active `nc_leave_hr_reviewer` row for the caller's `user_id`. `accessLevel` is not read. When no active reviewer exists, these routes return 403. Employee and manager routes still work.

| Method and path | Purpose | Input | Output | Service | Errors |
|---|---|---|---|---|---|
| `GET /leaves/hr-reviewers` | List reviewers, including inactive. | None. | `user_id`, `is_active`, `created_at`. | `identity` | 403. |
| `POST /leaves/hr-reviewers` | Add a reviewer. | Existing `user_id`. | The row. | `identity` | 404 unknown user. 409 already present. Reactivation is a separate call, not an insert. |
| `POST /leaves/hr-reviewers/{user_id}/deactivate` | Set `is_active` false. | None. | The row. | `identity` | 409 when this is the last active reviewer. |
| `POST /leaves/hr-reviewers/{user_id}/reactivate` | Set `is_active` true on an existing row. | None. | The row. | `identity` | 404 when the row was never created. |
| `POST /leaves/requests/exceptions` | Store an older retroactive request in one transaction. | Employee `job_code`, the apply fields, and `hr_exception_reason`. | The pending request with `is_hr_exception` true and `hr_exception_by` set to the caller. | `request_service` | Same balance and overlap checks as employee apply. 422 when the gap is inside the normal window. The employee route is the one to use then. |
| `POST /leaves/requests/{id}/hr-decision` | Approve or reject a pending request even when a manager is assigned. | `decision`, reason required on reject. | Status. | `decision_service` | 409 when not pending. Action `actor_kind` is `hr`. |
| `POST /leaves/requests/{id}/hr-reverse` | Reverse an approval into a rejection. | Reason. | Status `rejected`. | `decision_service` | 409 unless status is `approved`. Posts `restoration` rows. Does not delete the approve action. Does not reverse a rejection. |
| `POST /leaves/requests/{id}/hr-cancellations` | Cancel sessions on or after `start_date`, and any earlier HR cancellation. | Session ids and reason. | Cancellation with `is_after_start` set from the dates. | `request_service` | `actor_kind = 'hr'`. |
| `POST /leaves/policy-versions` | Open the next version. | Entitlement and weekend fields. `effective_from` must be the next 1 January after the current open version. | The new version and three type rows. | `policy_service` | 409 when a current version already has that `effective_from`, or when the date is not 1 January. Copies forward operational columns as null unless the body sets them. Does not rewrite balances. |
| `PATCH /leaves/policy/current` | Change notice, reminder, and retry settings on the current version. | The four operational fields, each optional. | The current version. | `policy_service` | 422 when a supplied interval is not `> 0`. Weekend, entitlement, and retro window are rejected if present in the body. |
| `GET /leaves/holidays` | Current holidays. | Year. | Current rows only. | `policy_service` | |
| `POST /leaves/holidays` | Add a current holiday. | Date and name. | The row. | `policy_service` | 409 when that date already has a current row. |
| `POST /leaves/holidays/{holiday_id}/corrections` | Replace a current holiday. | New date, new name, reason. | The new current row. | `policy_service` | The old row stays, with `is_current` false. 409 on a date collision. No delete route. |
| `POST /leaves/employees/{job_code}/joining-date` | Store a verified joining date. | `date_of_joining`. | The employee dates. | `policy_service` | 404 unknown employee. Does not invent a date. Does not backfill balances in the same call. The next accrual or upfront command picks the employee up. |
| `POST /leaves/employees/{job_code}/employment-dates` | Set `last_working_date`, and the reporting manager when included. | Optional `last_working_date`, optional `reporting_manager_user_id`. | The three leave-related employee fields. | `policy_service` | This writer is the safe default in section 2 and needs confirmation before the route is built. Clear manager with an explicit null, which makes later requests route to HR. Existing requests keep their snapshot. |
| `POST /leaves/adjustments` | Positive or negative adjustment. | `job_code`, `type_code`, `leave_year`, signed `quantity`, `reason`, idempotency token. | Bucket id and ledger id. | `adjustment_service` | Positive creates a bucket. Negative names `leave_balance_bucket_id` and requires available quantity to cover it. 409 on a repeated token. |
| `GET /leaves/reports/balances` | Balances for a year. | `leave_year`, optional `type_code`. | Rows. | `report_service` | |
| `GET /leaves/reports/requests` | Requests for a year. | `leave_year`, optional status. | Rows. | `report_service` | |
| `GET /leaves/reports/ledger` | Ledger for one employee. | `job_code`, `leave_year`. | Append-only lines. | `report_service` | |
| `GET /leaves/reports/balances.csv` and the matching request and ledger CSV routes | Export. | Same filters. | `text/csv`. | `report_service` | |

### Internal operations

These are not HTTP routes.

| Command | Transaction boundary | Behaviour |
|---|---|---|
| `python -m services.leave.commands upfront --year YYYY` | One transaction per employee. CL and SL commit or roll back together. | Posts CL and SL when `date_of_joining` is set. Idempotency `upfront:{job_code}:{type_code}:{leave_year}`. |
| `python -m services.leave.commands accrue --period YYYY-MM-DD` | One transaction per employee. | The period argument is that month's last day. Posts EL with the cumulative credit. Skips a null joining date, a join after month-end, and a last working date before month-end. Inserts `leave_accrued` in the same transaction. |
| `python -m services.leave.commands year-end --year YYYY` | One transaction per employee. CL, SL, and EL commit or roll back together. | Uses the policy whose `effective_from` is 1 January of that year. Does not expire reserved quantity. |
| `python -m services.leave.commands expiry-notices --on YYYY-MM-DD` | One transaction per notice insert. No balance update. | Runs only when the current policy's `expiry_notice_lead_days` is a non-empty array. A lead day N matches when `--on` plus N days is 31 December. The quantity is the available amount year-end would expire. No default interval. |
| `python -m services.leave.commands approval-reminders --on YYYY-MM-DD` | One transaction per reminder. No request update. | Runs only when `approval_reminder_after_days` is set. One reminder, due on the UTC date of `submitted_at` plus that many days, inserted when `--on` is on or after that date and the request is still `pending`. No repeat interval. |
| `python -m services.leave.commands outbox-worker` | One transaction per event, after the leave transaction has committed. | Claims pending rows. Inserts in-app notifications. A reminder whose request is no longer `pending` is processed with no notification. Email is skipped when no sender is configured. |
| `python -m services.leave.commands requeue-outbox --outbox-id UUID` | One transaction. | Operator recovery for a named `processing` or `failed` row. Sets `pending`. Does not reverse leave. |
| `python -m services.leave.commands bootstrap-hr-reviewer --user-id UUID` | One transaction. | Section 10. |

### Notification retrieval

| Method and path | Permission | Behaviour |
|---|---|---|
| `GET /notifications` | The authenticated login. | Returns that login's `nc_notification` rows. No other user's rows. |
| `POST /notifications/{notification_id}/read` | The recipient only. | Sets `read_at`. 404 for another recipient. Does not grant approval authority. |

There is no chatbot thread id and no conversation API.

## 7. Business-rule mapping

Frontend checks are not the control. The service and the database both apply.

| Rule | Where it is enforced |
|---|---|
| CL 7, SL 7, EL 16 | Seeded `nc_leave_type.annual_entitlement`. Type rows are immutable. `accrual_service` and `upfront` read the type on the 1 January policy. |
| Cumulative EL rounding to four places | `quantities.earned_leave_credit(month)`. `Decimal` with `ROUND_HALF_UP`. Tests lock the twelve-month table and the 16.0000 total. Stored as `Numeric(8, 4)`. |
| New-joiner proration | `accrual_service`. EL uses the full-year schedule from the joining month. CL/SL use `round(entitlement * eligible_months / 12, 4)` with the joining month counted. |
| Joining month counts in full | `accrual_service` eligibility. March joiner's March EL credit is `cumulative(3) - cumulative(2)`. |
| Last working date | `accrual_service`. Credit the month only when `last_working_date` is null or on or after month-end. |
| No negative available balance | Bucket and snapshot covering checks. `balance_service` rolls back when a session cannot be filled. No row is left partially reserved. |
| FIFO consumption | `balance_service` orders by `credit_date` ascending, then primary key ascending. `source_credit_date` is not in the `ORDER BY`. |
| Carry cap 30 | Type seed `carry_forward_cap`. `year_end_service` reads the cap on the 1 January version and stores it on `applied_cap_quantity`. |
| Newest available credits expire first | `year_end_service` orders by `credit_date` descending, then primary key descending. Reserved quantity is excluded from the eligible sum. |
| Saturday and Sunday exclusion | `calendar.expand_sessions` reads the snapshotted policy flags. Default seed is both true. |
| Company holidays | `calendar.expand_sessions` skips `is_current` holidays. Later corrections do not update existing day rows. |
| Half-day sessions | `nc_leave_request_day.quantity = 0.5000` and session check. A full day inserts both sessions. |
| Overlap | Partial unique index on active `(job_code, leave_date, session)`. The submit transaction rolls back on conflict. |
| Seven-day inclusive retroactive window | `request_service` copies `retroactive_window_days` onto the request. `submitted_date - earliest_leave_date <= window`. Reason required when retroactive. |
| Older retroactive requests | Employee apply returns 422. `POST /leaves/requests/exceptions` requires an active reviewer and writes `is_hr_exception`, `hr_exception_by`, and `hr_exception_reason`. The database check requires that pair. |
| Manager approval | `decision_service` matches `assigned_approver_user_id`. Snapshot is taken from `reporting_manager_user_id` at submit. Null manager sets `routed_to = 'hr'`. |
| HR override | Active reviewer. Pending decisions use approve or reject with `actor_kind = 'hr'`. Reversal of an approval uses `hr_reverse` and restoration rows. |
| Reserve on submit | `request_service` plus `balance_service`. Ledger `reservation`, `reserved_delta > 0`. `used` unchanged. Outbox `leave_submitted` in the same transaction. |
| Release on reject or pending cancellation | `reservation_release`. If `expiry_processed_at` is set, `expired_delta` equals the released amount. Otherwise expired delta is 0. |
| Usage on approval | `usage`: reserved down, used up, equal magnitude, expired unchanged. Conditional status update from `pending`. |
| Partial cancellation and restoration | Cancellation day unique on the session. Pending sessions use `release-reserved`. Approved sessions use `restore-used`. Only the named sessions change `blocks_calendar`. |
| Year-end reservations | `year_end_service` expires available only and sets `expiry_processed_at`. Later release or restoration adds the same amount to expired. Approval after expiry is usage and does not expire the reserved part. |
| Policy versioning | New version service accepts only a future 1 January. Requests keep their policy and type ids. Accrual does not retarget `leave_type_id` on an open snapshot. |
| HR adjustments | `adjustment_service`. Active reviewer, reason, `actor_kind = 'hr'`, key `hr-adjustment:{token}` on the bucket and the ledger. Negative path refuses when available is short. |
| No CL/SL departure clawback | `accrual_service` has no departure reversal for upfront credits. Unused available quantity expires at year-end. |
| Employee departure signal | `last_working_date` only. There is no notice-period column. |
| Rejected requests stay closed | No service method updates a rejected request to pending or approved. `reservation_cycle` check stays `= 1`. |
| Notification outbox | Leave and scheduler transactions insert `nc_leave_outbox` only. `outbox_service` worker inserts `nc_notification` after commit. Unique keys stop duplicate events and duplicate recipient rows. |
| Attendance | `attendance_contract.approved_sessions` is a read. Leave approval does not call it. No attendance foreign key. |

## 8. Alembic plan

Add one new file under `alembic/versions/`. Its `down_revision` is `"6653aefa3eac"`. Do not edit `6653aefa3eac_initial_schema.py`. Do not generate this file in the planning task. Do not execute it.

Hand-write the operations. After the models are imported, a developer may run autogenerate against a disposable database and diff it with this file. Apply the hand-written file. Do not replace it with a raw autogenerate.

### Upgrade

1. Add nullable `reporting_manager_user_id` `UUID` on `nc_employee_details`, foreign key to `nc_user.user_id`, and index `ix_nc_employee_details_reporting_manager_user_id`.
2. Add nullable `date_of_joining` `DATE` and nullable `last_working_date` `DATE`.
3. Add the check `last_working_date IS NULL OR date_of_joining IS NULL OR last_working_date >= date_of_joining`.
4. Drop `nc_leave_request`, then drop `nc_leave_balance`. Nothing else references them. Do not drop users, employees, projects, payslips, or any other table.
5. Create the fifteen tables in this order: `nc_leave_policy`, `nc_leave_type`, `nc_company_holiday`, `nc_leave_balance`, `nc_leave_balance_bucket`, `nc_leave_request`, `nc_leave_request_day`, `nc_leave_allocation`, `nc_leave_request_action`, `nc_leave_cancellation`, `nc_leave_cancellation_day`, `nc_leave_transaction`, `nc_leave_outbox`, `nc_notification`, `nc_leave_hr_reviewer`.
6. Create generated columns, checks, ordinary indexes, and partial unique indexes in the same revision.
7. Insert policy version 1 and the CL, SL, and EL rows. Operational columns null. `effective_from` uses the confirmed 1 January date from section 2. Do not insert holidays, balances, buckets, requests, or reviewers.

Self foreign keys on holiday, bucket, and transaction are declared on the table that owns them. The order above already places each referenced table first. Transaction comes after allocation, action, and cancellation day. Notification comes after outbox, request, and cancellation.

### Downgrade

Downgrade deletes every new leave row.

1. Drop tables in reverse dependency order: notification, outbox, HR reviewer, transaction, cancellation day, cancellation, action, allocation, request day, request, bucket, balance, holiday, type, policy.
2. Drop the employee check, the reporting-manager index and foreign key, and the three columns.
3. Recreate empty `nc_leave_balance` and `nc_leave_request` with the original columns and foreign keys from `6653aefa3eac`:

`nc_leave_balance`: `leave_balance_code` UUID primary key, `job_code` UUID not null FK to `nc_user.user_id`, `leave_type` varchar(50), `leave_per_year` integer, `carry_forward` integer, `leave_used` integer, `status` integer, `updated_by` UUID FK to `nc_user.user_id`, `update_datetime` timestamptz, `f1` integer, `f2` boolean.

`nc_leave_request`: `leave_request_code` UUID primary key, `job_code` UUID not null FK to `nc_employee_details.job_code`, `leave_type` varchar(50), `leave_count` integer, `approvedBy` UUID FK to `nc_user.user_id`, `leave_comment` varchar(50), `status` integer, `updated_by` UUID FK to `nc_user.user_id`, `update_datetime` timestamptz, `f1` integer, `f2` boolean.

No `ON DELETE` clause, matching the initial revision. No secondary indexes, matching that revision.

### Checks before anyone runs it

- `down_revision` is exactly `6653aefa3eac`.
- The old revision file is unchanged.
- The upgrade drops only the two legacy leave tables.
- Table count created is fifteen.
- Seed count is one policy row and three type rows.
- Reviewer count after upgrade is zero.
- Downgrade restores the legacy column names, including `approvedBy`, `f1`, and `f2`.
- Run upgrade and downgrade on a disposable copy. Then run upgrade again and compare `\d` output with the models.

### Deployment sequence

The revision is released with the cutover code, not before it.

1. Deploy the build that contains the new models, the removed old routes, and the new routes.
2. Stop the old process so it cannot serve the legacy leave routes during the upgrade.
3. Run `alembic upgrade head` on the target database.
4. Start the new process.
5. Run the HR bootstrap if HR operations are needed. Employee and manager routes do not wait for it.
6. Run upfront and accrual only after joining dates that should count have been verified. Employees with a null joining date are skipped.

Running the upgrade while the old process is still serving breaks `createLeaves`, `getLeavesCount`, `getApplyLeaves`, `getLeaveHistory`, and `updateLeaves` immediately. Starting the new process before the upgrade makes employee and leave queries fail, because the new employee mapping selects the three new columns.

Do not stamp the database by hand. Do not run the initial revision again.

## 9. HR reviewer bootstrap

The migration does not insert a reviewer. `accessLevel` is not consulted.

Command:

```text
LEAVE_HR_BOOTSTRAP_CONFIRM=yes python -m services.leave.commands bootstrap-hr-reviewer --user-id <uuid>
```

Restrictions:

- The process environment variable `LEAVE_HR_BOOTSTRAP_CONFIRM` must be exactly `yes`. The value is not stored in the repository and is not an `accessLevel`.
- The command refuses when `nc_leave_hr_reviewer` already contains any row.
- `--user-id` must be an existing `nc_user.user_id` whose `deleted` flag is not true.
- The command does not read or write `accessLevel`.
- `created_by` is null on this first row, because no reviewer exists to record. `is_active` is true. `created_at` is the database clock.

Audit:

- The reviewer row is the durable record.
- The command logs `user_id`, the OS user from `getpass.getuser()`, and the timestamp on logger `nucleus.leave.bootstrap`.
- No sixteenth table is added. A membership-history table is not in the approved design.

Later changes use the HR reviewer routes and require an already active reviewer. The API refuses to deactivate the last active reviewer so the one-time command is not required again.

When no active reviewer exists:

- Employee balance, apply, history, and cancellation still run.
- A null reporting manager routes the request to HR. The outbox payload contains no reviewer recipients. The employee notification is still created.
- Manager approval still runs for requests that have a snapshotted approver.
- HR decision, reversal, exception, adjustment, holiday correction, date verification, policy edits, reports, and reviewer changes return 403.

## 10. Testing strategy

The repository has no tests. The first implementation phase adds pytest and httpx as test dependencies. Tests that touch PostgreSQL features use `TEST_DATABASE_URL`. The fixture refuses to run when that URL's database name is `nucleus`.

SQLite is not used for leave persistence tests. It cannot express stored generated columns, partial unique indexes, `JSONB`, `make_date`, `EXTRACT` in the same form, or `FOR UPDATE`.

Pure tests that do not need a database:

- The twelve EL credits and the 16.0000 sum.
- March joiner sum 13.3333.
- CL/SL proration, including a 1 January joiner at 7.0000.
- Session expansion around weekends and holidays.
- The inclusive seven-day comparison and the eight-day rejection.

PostgreSQL tests, in this order:

1. Model metadata `create_all` on an empty disposable database. Assert the fifteen table names, generated columns, partial indexes, and checks. Insert violations for overlap, cycle other than 1, unpaid type, carry-source fields, and negative available.
2. Ledger and balance service tests inside a rolled-back transaction, then committed idempotency tests on a fresh database.
3. Request, decision, cancellation, accrual, and year-end service tests.
4. API tests with FastAPI `TestClient`, including 404 and 409 employee resolution, manager 403, and HR 403 when the reviewer table is empty.
5. Concurrency: two sessions apply for the same half day, and two sessions apply for more than the available balance.
6. Worker tests: a raised email error leaves the leave row, keeps the in-app row, and records outbox retry state. A second worker pass does not insert a second notification.
7. Migration upgrade, downgrade, and upgrade again on a disposable database that first has the initial revision.
8. Attendance contract test: the read function returns approved `blocks_calendar` sessions and does not require an attendance table.

Practical command order for a developer: `pytest tests/leave/unit`, then `pytest tests/leave/models`, then `pytest tests/leave/services`, then `pytest tests/leave/api`, then `pytest tests/leave/concurrency`, then `pytest tests/leave/migration`.

Each service test that changes balances asserts snapshot components equal the sum of buckets, and both equal the sum of ledger deltas.

## 11. Implementation roadmap

Each phase is one reviewable commit on `feature-leave-management`. Do not push unless asked. Do not run Alembic against `nucleus` in any phase. Phases 1 through 12 do not import the new models from `main.py`, so the deployed application keeps the current leave routes until phase 13.

### Phase 1. Quantity and calendar rules

- Objective: lock the rounding and session rules without a database.
- Files: `requirements.txt` (pytest and httpx), `services/leave/__init__.py`, `services/leave/quantities.py`, `services/leave/calendar.py`, `tests/leave/test_quantities.py`, `tests/leave/test_calendar.py`, `tests/conftest.py` with the `nucleus` database-name refusal for later phases.
- Depends on: nothing.
- Tasks: implement cumulative EL credits, CL/SL proration, weekend and holiday expansion, same-year check, and the inclusive day gap. Use `Decimal` only.
- Tests: the pure tests in section 10.
- Done when: the twelve-month table totals 16.0000 and a full day produces two session values of 0.5000.
- Commit: yes.

### Phase 2. Leave model modules

- Objective: map the fifteen tables without loading them into the running app.
- Files: the five `models/leave_*.py` files, `tests/leave/test_models.py`.
- Depends on: phase 1 only for the test runner.
- Tasks: classes, keys, checks, generated columns, partial indexes. Do not edit `models/leaves.py`, `models/employeeDetails.py`, or `alembic/env.py`.
- Tests: disposable PostgreSQL constraint tests. The fixture imports the new modules and the existing user and employee models. It does not import `models.leaves`.
- Done when: illegal overlap, bad carry source, and a second open policy fail, and a legal EL bucket insert succeeds.
- Commit: yes.

### Phase 3. Ledger and balance service

- Objective: one transactional way to post every delta.
- Files: `services/leave/ledger.py`, `services/leave/balance_service.py`, `tests/leave/test_ledger.py`, `tests/leave/test_fifo.py`.
- Depends on: phase 2.
- Tasks: lock order, FIFO split of 0.5000, snapshot and bucket updates, idempotency keys, entry-type signs.
- Tests: FIFO order including a 1 January carry bucket before a month-end bucket. Split across two buckets. Insufficient balance rolls back with no allocation left behind. Replay does not double-post.
- Done when: snapshot sums match buckets and ledger deltas.
- Commit: yes.

### Phase 4. Identity

- Objective: one employee and HR gate for later services.
- Files: `services/leave/identity.py`, `tests/leave/test_identity.py`.
- Depends on: phase 2.
- Tasks: 404, 409, manager match, active reviewer match. No `accessLevel` branch.
- Tests: zero employees, two employees, null `deleted`, inactive reviewer.
- Done when: those cases return the planned status and HR is false for every access level without a reviewer row.
- Commit: yes.

### Phase 5. Accrual and upfront allocation

- Objective: post CL, SL, and EL credits.
- Files: `services/leave/accrual_service.py`, the `upfront` and `accrue` commands in `services/leave/commands.py`, `tests/leave/test_accrual.py`.
- Depends on: phases 1 and 3.
- Tasks: joining-date skip, joining-month inclusion, last-working-date rule, idempotent bucket and ledger, `leave_accrued` outbox insert in the same transaction.
- Tests: full year 16.0000, March joiner 13.3333, second run no-op, null joining date skipped, departure before month-end skipped.
- Done when: those tests pass on PostgreSQL.
- Commit: yes.

### Phase 6. Submit a request

- Objective: reservation on submit.
- Files: `services/leave/request_service.py` submit path, `tests/leave/test_submit.py`.
- Depends on: phases 1, 3, 4, and 5.
- Tasks: policy snapshot, session rows, route to manager or HR, reserve, submit action, outbox row. No notification row.
- Tests: overlap rollback, cross-year rejection, seven-day and eight-day retroactive cases, EL before month-end credit rejected.
- Done when: a submitted request increases reserved and leaves used unchanged.
- Commit: yes.

### Phase 7. Decisions

- Objective: approval, rejection, and HR reversal of an approval.
- Files: `services/leave/decision_service.py`, `tests/leave/test_decision.py`.
- Depends on: phases 4 and 6.
- Tasks: conditional pending update, usage, release, `hr_reverse`, restoration. No rejection reopen.
- Tests: second decision is a no-op. HR can decide a manager-routed request. HR cannot reverse a rejection. Non-approver is refused.
- Done when: usage and release keys block a second post.
- Commit: yes.

### Phase 8. Cancellation

- Objective: partial and full cancellation.
- Files: cancellation methods on `request_service.py`, `tests/leave/test_cancellation.py`.
- Depends on: phases 6 and 7.
- Tasks: pending release, approved restoration, employee blocked on or after start, HR allowed, header status only when every session is cancelled.
- Tests: one session of a full day, duplicate session id, employee after start.
- Done when: the cancelled session has `blocks_calendar` false and the other session still blocks.
- Commit: yes.

### Phase 9. Year-end

- Objective: expiry and carry-forward.
- Files: `services/leave/year_end_service.py`, year-end command, `tests/leave/test_year_end.py`.
- Depends on: phases 3 and 5.
- Tasks: newest-available expiry, one new bucket per carried source, `credit_date` 1 January of the new year, reserved left in place, `expiry_processed_at` set.
- Tests: the 20 plus 14 case expires 4 from the newest credits and carries 30. A later release does not restore available balance. A second year-end run does not carry again. CL and SL available quantities expire.
- Done when: those assertions hold and FIFO still consumes the new 1 January bucket before later month-end credits.
- Commit: yes.

### Phase 10. HR maintenance

- Objective: reviewers, policy, holidays, adjustments, and the confirmed employee-date writes.
- Files: `services/leave/policy_service.py`, `services/leave/adjustment_service.py`, `tests/leave/test_policy.py`, `tests/leave/test_adjustment.py`.
- Depends on: phases 3 and 4. The employment-date writer waits on the confirmation in section 2.
- Tasks: reviewer add and deactivate, next-January policy, operational column patch, holiday correction, positive and negative adjustment.
- Tests: last reviewer cannot be deactivated. Negative adjustment refused when it would touch reserved quantity. Policy patch cannot change EL from 16. Holiday correction keeps the old row.
- Done when: those tests pass.
- Commit: yes.

### Phase 11. Outbox worker and notification reads

- Objective: deliver in-app events after commit.
- Files: `services/leave/outbox_service.py`, `services/leave/notification_service.py`, worker and requeue commands, `tests/leave/test_outbox.py`.
- Depends on: phase 2, and the outbox inserts from phases 5 through 8.
- Tasks: claim pending rows, insert notifications, skip email when unconfigured, honour a configured retry bound, leave null retry settings uncapped, requeue command.
- Tests: leave row remains after a forced delivery error. Second pass does not duplicate the notification. Null max attempts does not set `failed`. A set max attempts does.
- Done when: those tests pass without a mail package.
- Commit: yes.

### Phase 12. Reports and attendance read contract

- Objective: HR reads and the downstream attendance shape.
- Files: `services/leave/report_service.py`, `services/leave/attendance_contract.py`, `tests/leave/test_reports.py`, `tests/leave/test_attendance_contract.py`.
- Depends on: phases 6 and 7.
- Tasks: balance, request, and ledger queries. CSV. Approved-session read model. No attendance table.
- Tests: a non-reviewer is refused at the service. The contract returns `first_half` and `second_half` separately.
- Done when: those tests pass.
- Commit: yes.

### Phase 13. API and migration cutover

- Objective: switch the running application in one commit.
- Files: `models/employeeDetails.py`, `models/leaves.py`, `alembic/env.py` only if the registration import needs a comment or an extra import, `endpoints/leaves.py`, `endpoints/leave_hr.py`, `endpoints/notifications.py`, `main.py`, `schemas/leaves.py`, `schemas/leave_requests.py`, `schemas/leave_hr.py`, `schemas/notifications.py`, `schemas/apiResponses.py`, `alembic/versions/<new>_leave_management.py`, `tests/leave/test_api.py`, `tests/leave/test_migration.py`.
- Depends on: phases 1 through 12, and confirmation of the policy `effective_from` date.
- Tasks: add the three employee columns to the model. Remove the legacy leave classes. Register the new models. Replace the five routes. Add the routes in section 6. Hand-write the revision in section 8. Do not execute it against `nucleus`.
- Tests: API authorization and migration upgrade/downgrade on a disposable database.
- Done when: the disposable database upgrades and downgrades, and the API tests pass against that schema. `nucleus` is untouched.
- Commit: yes.

### Phase 14. Bootstrap command

- Objective: the one-time reviewer load.
- Files: bootstrap function in `services/leave/commands.py`, `tests/leave/test_bootstrap.py`.
- Depends on: phase 13 models. The command is not an Alembic data step.
- Tasks: environment gate, empty-table guard, user existence check, log line.
- Tests: missing environment variable, second run, unknown user, and a user with `accessLevel` 3 but a valid id still succeeds only because the id exists, not because of the level.
- Done when: the command inserts one active row and a later API deactivate of that only row is refused.
- Commit: yes.

### Phase 15. Scheduled command wiring notes

- Objective: document how operations run the commands. No new infrastructure package.
- Files: a short module docstring in `services/leave/commands.py` and `tests/leave/test_commands.py` for argument parsing.
- Depends on: phases 5, 9, 11, and 14.
- Tasks: argument validation for month-end dates and years. The host scheduler, whether cron, a Windows task, or a container, is outside this repository until an operator names it.
- Tests: a bad period is rejected before a session opens.
- Done when: `--period` rejects a date that is not month-end.
- Commit: yes.

## 12. Risks

| Risk | Why it is real | What the plan does |
|---|---|---|
| Current leave API | The five routes and integer schemas do not match the new tables. `createLeaves` also writes the login id into a column whose replacement foreign key is the employee id. | Remove the routes in the same release as the migration. Do not shim them. |
| Multiple employee rows | `user_id` is not unique. The design forbids a new unique constraint. | Keep 404 and 409. |
| `job_code` ownership | Today the balance foreign key points at `nc_user.user_id` while the request foreign key points at the employee. | New leave tables all use `nc_employee_details.job_code`. Payslip `job_code` is not retargeted. |
| Manager identity | Apply currently stores `nc_project.project_lead`. | Snapshot `reporting_manager_user_id`. Until someone sets it, the request routes to HR. |
| Generated columns | This codebase has none. Autogenerate support is a poor author for them. | Hand-write `Computed(..., persisted=True)` and the migration SQL. |
| Decimal arithmetic | Current leave quantities are Python and database integers. | `Decimal` and `Numeric(8, 4)` on every quantity path. Tests lock the rounding table. |
| Bucket consistency | A session can split across buckets because monthly credits are not multiples of 0.5. | Allocation rows plus a service sum check of 0.5000 before commit. |
| Concurrent applications | Two requests can pass a read of available balance. | Snapshot `FOR UPDATE`, then buckets in FIFO order, then the partial unique session index. |
| Year-end release | A naive release would put reserved days back into available after expiry. | `expired_delta` matches the release when `expiry_processed_at` is set. Covered by phase 9 tests. |
| Restoration idempotency | Retrying a cancel could restore twice. | Unique cancellation day and `restore-used:{allocation_id}`. |
| HR bootstrap | The first reviewer cannot come from the migration or from `accessLevel`. | Section 9 command, and the last-reviewer guard. |
| Attendance | No module exists. | Read contract only. |
| Notification worker | No worker or mail library exists. | Polling command. Email skipped until a transport is confirmed. |
| Tests | None exist, and SQLite cannot represent the constraints. | PostgreSQL disposable database, phased as above. |

## 13. Recommended order and the first task

Implement phases 1 through 15 in that order. Phase 4 can be developed beside phase 3 after phase 2. Phase 13 is the first phase that changes the running API and the only phase that adds the Alembic revision. Do not upgrade `nucleus` as part of that commit.

### First implementation task

Phase 1 only.

Files expected to change:

- `requirements.txt`
- `services/leave/__init__.py`
- `services/leave/quantities.py`
- `services/leave/calendar.py`
- `tests/conftest.py`
- `tests/leave/test_quantities.py`
- `tests/leave/test_calendar.py`

Tests required before that phase is complete:

- Months 1 through 12 produce 1.3333, 1.3334, 1.3333, 1.3333, 1.3334, 1.3333, 1.3333, 1.3334, 1.3333, 1.3333, 1.3334, 1.3333.
- The sum is 16.0000.
- A March joiner from March through December sums to 13.3333.
- Twelve independent roundings of `16 / 12` are not used.
- A 1 January CL or SL allocation is 7.0000.
- A full day expands to `first_half` and `second_half`.
- Saturday, Sunday, and a current holiday are excluded under the default flags.
- A range that starts in one calendar year and ends in the next is rejected.
- A gap of seven calendar days is inside the window. A gap of eight is outside it.

No model, migration, route, or database is part of this first task.

### Confirm before implementation

| Item | Safe default if confirmed as acceptable |
|---|---|
| `LEAVE_DATABASE_DESIGN(2).md` is absent. | Use `LEAVE_DATABASE_DESIGN.md`. |
| Policy version 1 `effective_from`. | `2026-01-01`. Needed before phase 13, not before phase 1. |
| Calendar date of `submitted_at`. | UTC. |
| Who writes `reporting_manager_user_id` and `last_working_date`. | An active HR reviewer, through the leave HR routes. |
| Email transport. | Skip email until a transport is specified. In-app delivery still happens. |
| Where the OS scheduler lives. | Outside this repository. The commands are the interface. |

No other design decision is left open by this plan. Do not start implementation until the filename confirmation is accepted. Do not upgrade a database as part of planning.
