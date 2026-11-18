# Leave Management Project Roadmap

This file records what the leave implementation contains and where that work sits. It is not a claim that production has been deployed.

`HEAD` is `8ca0d61 feat(leaves): add safe HR reviewer bootstrap`. Phases 1 through 14 are in that history. The Alembic revision `e7a1c4b89f20` is in the repository and has not been applied to `nucleus`. The working tree, which is not committed, holds the later command, notification, and notice changes listed below.

## 2. Modules

| Module | Purpose |
|---|---|
| Quantities and calendar | Round leave to four decimal places, calculate earned leave, and expand a request into half-day sessions. |
| Identity | Resolve the active employee, the snapshotted manager, and an active HR reviewer. Access level is not treated as HR. |
| Ledger | Append every balance movement once and apply it to one credit bucket. |
| Balance | Lock an employee's balance and consume credit in first-in, first-out order. |
| Accrual | Post casual, sick, and earned leave credits, and skip employees with no joining date. |
| Requests | Submit and cancel leave, reserve balance, and record the outbox event in the same transaction. |
| Decisions | Approve, reject, or reverse an approval without reopening a rejection. |
| Year-end | Expire unused leave and carry earned leave into the next year, up to the policy cap. |
| Policy and holidays | Maintain HR reviewers, the open policy, holidays, joining date, last working date, and reporting manager. |
| Adjustments | Post an audited HR credit or write-off without reducing reserved or used leave. |
| Outbox and notifications | Deliver in-app notifications after the leave transaction has committed, and mark them read. |
| Reports | Give HR a read of balances, requests, and ledger lines, including CSV export. |
| Attendance contract | Expose approved half-day sessions for a future attendance module. No attendance table is added. |
| Commands | Operator entry points for allocation, accrual, year-end, the notification worker, requeue, and the first HR reviewer. Expiry notices and approval reminders are in the working tree. |
| API and migration | The leave and notification routers are mounted. The migration file exists and has not been applied to `nucleus`. |

## 3. Development phases

| Phase | Name | Where it stands |
|---|---|---|
| 1 | Quantity and calendar rules | Committed in `80a271a`. |
| 2 | Leave model modules | Committed in `125a066`. |
| 3 | Ledger and balance service | Committed in `571bb42` and `60537f3`. |
| 4 | Identity | Committed in `80fbd45`. `services/leave/identity.py` resolves the active employee, the mapped reporting manager, and an active HR reviewer. It does not read `accessLevel` or `nc_project`. |
| 5 | Accrual and upfront allocation | Committed in `a46a954`. |
| 6 | Submit a request | Committed in `43f3ee6`. |
| 7 | Decisions | Committed in `e73d158`. |
| 8 | Cancellation | Committed in `b0a52c1`. |
| 9 | Year-end | Committed in `ce84f53`. |
| 10 | HR maintenance | Committed in `46fef0f` and `80fbd45`. Joining date, last working date, and reporting manager are written by `set_joining_date` and `set_employment_dates`. Only an active HR reviewer can call them. |
| 11 | Outbox worker and notification reads | Committed in `9593c2f`. Mark-as-read uses a conditional update in the working tree. |
| 12 | Reports and attendance read contract | Committed in `ea3b86a`. |
| 13 | API and migration cutover | Committed in `80fbd45`. `main.py` mounts `leaves`, `leave_hr`, and `notifications` at `/api/1.0`. Revision `e7a1c4b89f20` is in `alembic/versions`. It has not been applied to `nucleus`. |
| 14 | Bootstrap command | Committed in `8ca0d61`. It requires `LEAVE_HR_BOOTSTRAP_CONFIRM=yes` and a matching `--confirm-database`, and it refuses to run once any reviewer row exists. |
| 15 | Scheduled commands | The command module is committed in `8ca0d61`. The working tree adds one transaction per employee, continue-on-failure, `expiry-notices`, and `approval-reminders`. No host scheduler is installed. |

## 4. Working tree, not committed

These changes are present for review and are not in Git:

- Upfront allocation, monthly accrual, and year-end commit one transaction per employee and continue after an employee failure.
- `expiry-notices` and `approval-reminders` insert outbox rows only. They do nothing until an active HR reviewer sets `expiry_notice_lead_days` or `approval_reminder_after_days` through `PATCH /api/1.0/leaves/policy/current`. Version 1 leaves both null. Duplicate lead days are rejected. `[30, 7]` is valid and produces one notice date per lead day.
- A reminder whose request is no longer pending is marked processed with no in-app notification and no email.
- Mark-as-read updates `read_at` only when it is still null.
- Email stays an optional callable. No provider, host, port, credential, or from-address is configured. A successful callable sets `email_status` to `sent`. No sender, or a sender with no address, sets `skipped`. A sender exception sets `failed` and does not undo the leave transaction.

## 5. Not done

- `nucleus` has not been migrated. `nucleus_drift_copy` is not a test or migration target.
- The first HR reviewer has not been bootstrapped in production.
- No scheduler runs the operator commands.
- Email has no transport.
- This work has not been committed, pushed, or deployed.

## 6. Operator commands

The process environment must point `DATABASE_URL` at the intended database. Tests use `TEST_DATABASE_URL` and do not call the application session.

```
python -m services.leave.commands upfront --year 2026
python -m services.leave.commands accrue --period 2026-02-28
python -m services.leave.commands year-end --year 2026
python -m services.leave.commands expiry-notices --on 2026-12-01
python -m services.leave.commands approval-reminders --on 2026-11-08
python -m services.leave.commands outbox-worker --limit 50
python -m services.leave.commands requeue-outbox --outbox-id <uuid>
```

Bootstrap is separate and is committed:

```
LEAVE_HR_BOOTSTRAP_CONFIRM=yes python -m services.leave.commands bootstrap-hr-reviewer --user-id <uuid> --confirm-database <database-name>
```
