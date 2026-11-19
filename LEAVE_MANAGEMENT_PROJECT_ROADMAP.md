# Leave Management Project Roadmap

This file records what the leave implementation contains and where that work sits. It is not a claim that production has been deployed.

`HEAD` at the start of the integration pass was `bf3dc1d feat(leaves): complete leave operations and notifications`. Phases 1 through 15, including per-employee command transactions, expiry notices, approval reminders, and notification delivery, are in that history. Revision `e7a1c4b89f20` still creates the leave tables and the original three-type seed. Revision `b7e2c91a4d08` drops `nc_leave_hr_reviewer`. Revision `c3a91e7b4d20` changes that seed to earned leave only. None of these revisions has been applied to `nucleus`.

## 2. Modules

| Module | Purpose |
|---|---|
| Quantities and calendar | Round leave to four decimal places, credit 2 earned-leave days each month, and expand a request into half-day sessions. |
| Identity | Resolve the active employee and the snapshotted reporting manager. HR is central access level 5, not a leave table. |
| Ledger | Append every balance movement once and apply it to one credit bucket. |
| Balance | Lock an employee's balance and consume credit in first-in, first-out order. |
| Accrual | Post 2 earned-leave days at each month end and skip employees with no joining date. Casual and sick leave are not credited. |
| Requests | Submit and cancel leave, reserve balance, and record the outbox event in the same transaction. |
| Decisions | Approve, reject, or reverse an approval without reopening a rejection. |
| Year-end | Expire unused leave and carry earned leave into the next year, up to the policy cap. |
| Policy and holidays | Maintain the open policy, holidays, and, until Employee Details owns them, joining date, last working date, and reporting manager. |
| Adjustments | Post an audited HR credit or write-off without reducing reserved or used leave. |
| Outbox and notifications | Deliver in-app notifications after the leave transaction has committed, and mark them read. |
| Reports | Give HR a read of balances, requests, and ledger lines, including CSV export. |
| Attendance contract | Expose approved half-day sessions for a future attendance module. No attendance table is added. |
| Commands | Operator entry points for allocation, accrual, year-end, notices, reminders, the notification worker, and requeue. |
| API and migration | The leave and notification routers are mounted. Employment is read from the employee row. Policy documents are read from Google Drive when configured. Revisions `e7a1c4b89f20`, `b7e2c91a4d08`, and `c3a91e7b4d20` exist and have not been applied to `nucleus`. |

## Leave policy

The supported category is earned leave (EL) only. Casual leave and sick leave are rejected. The annual entitlement is 24.0000 days. Each ended month credits 2.0000 days for an employee who has joined by that month end and has not left before it. A second accrual for the same employee and month does not post again.

Version 1 remains effective on 1 January 2026. The existing earned-leave carry-forward cap of 30 days, expiry at the leave-year end, and the joining-month rule are unchanged. This policy statement does not add an opening balance, and it does not change how much earned leave may be carried.

## 3. Development phases

| Phase | Name | Where it stands |
|---|---|---|
| 1 | Quantity and calendar rules | Committed in `80a271a`. |
| 2 | Leave model modules | Committed in `125a066`. |
| 3 | Ledger and balance service | Committed in `571bb42` and `60537f3`. |
| 4 | Identity | Committed in `80fbd45`. `services/leave/identity.py` resolves the active employee and the mapped reporting manager. It does not decide HR and it does not read `nc_project`. HR is `nc_user.accessLevel` 5. |
| 5 | Accrual and upfront allocation | Committed in `a46a954`. |
| 6 | Submit a request | Committed in `43f3ee6`. |
| 7 | Decisions | Committed in `e73d158`. |
| 8 | Cancellation | Committed in `b0a52c1`. |
| 9 | Year-end | Committed in `ce84f53`. |
| 10 | HR maintenance | Committed in `46fef0f` and `80fbd45`. Joining date, last working date, and reporting manager are written by `set_joining_date` and `set_employment_dates`. The working tree now requires HR Admin, access level 5. |
| 11 | Outbox worker and notification reads | Committed in `9593c2f`. Mark-as-read uses a conditional update, included in `bf3dc1d`. |
| 12 | Reports and attendance read contract | Committed in `ea3b86a`. |
| 13 | API and migration cutover | Committed in `80fbd45`. `main.py` mounts `leaves`, `leave_hr`, and `notifications` at `/api/1.0`. Revision `e7a1c4b89f20` is in `alembic/versions`. It has not been applied to `nucleus`. |
| 14 | Bootstrap command | Committed in `8ca0d61` and retired in the working tree. An organization admin assigns HR Admin with `POST /api/1.0/create-user` or `PUT /api/1.0/users/{user_id}/access-level`. The command is no longer registered. |
| 15 | Scheduled commands | Committed in `bf3dc1d`. One transaction per employee, continue-on-failure, `expiry-notices`, and `approval-reminders`. No host scheduler is installed. |

## 4. Notices, reminders, and email

These behaviors are in `bf3dc1d`:

- Upfront allocation, monthly accrual, and year-end commit one transaction per employee and continue after an employee failure.
- `expiry-notices` and `approval-reminders` insert outbox rows only. They do nothing until an HR Admin sets `expiry_notice_lead_days` or `approval_reminder_after_days` through `PATCH /api/1.0/leaves/policy/current`. Version 1 leaves both null. Duplicate lead days are rejected. `[30, 7]` is valid and produces one notice date per lead day.
- A reminder whose request is no longer pending is marked processed with no in-app notification and no email.
- Mark-as-read updates `read_at` only when it is still null.
- Email stays an optional callable. No provider, host, port, credential, or from-address is configured. A successful callable sets `email_status` to `sent`. No sender, or a sender with no address, sets `skipped`. A sender exception sets `failed` and does not undo the leave transaction.

## 5. Not done

- `nucleus` has not been migrated. `nucleus_drift_copy` is not a test or migration target.
- No production user has been assigned access level 5. An organization admin can assign it with `POST /api/1.0/create-user` or change an existing active user with `PUT /api/1.0/users/{user_id}/access-level`. A caller cannot change their own level. The reviewer bootstrap command is gone.
- No scheduler is installed in the API process. Monthly accrual runs only when an operator or the host scheduler starts `python -m workers.leave_monthly_accrual`.
- Email has no transport.
- The integration in section 7 has not been committed, pushed, or deployed.
- Google Drive has no folder id and no service-account file in this repository.

## 6. Operator commands

The process environment must point `DATABASE_URL` at the intended database. Tests use `TEST_DATABASE_URL` and do not call the application session.

```
python -m services.leave.commands upfront --year 2026
python -m services.leave.commands accrue --period 2026-02-28
python -m services.leave.commands accrue-due --as-of 2026-03-01
python -m workers.leave_monthly_accrual
python -m services.leave.commands year-end --year 2026
python -m services.leave.commands expiry-notices --on 2026-12-01
python -m services.leave.commands approval-reminders --on 2026-11-08
python -m services.leave.commands outbox-worker --limit 50
python -m services.leave.commands requeue-outbox --outbox-id <uuid>
```

`accrue-due` and `python -m workers.leave_monthly_accrual` credit every eligible month from 1 January 2026 through the last completed month. On 1 May 2026 that range is 31 January through 30 April. Each month is 2 earned-leave days. A month the employee had not joined, or a month whose last day is after the last working date, is skipped. A month that already has a credit is replayed and the existing balance and ledger row stay as they are. A second run does not add another credit. If one employee fails, that employee's uncommitted months roll back and the other employees still commit. The next run credits the missing months and replays the months already stored. The current month is never credited. The API process does not start either command. Schedule one of them from the host after each month ends, and only after `nucleus` has been upgraded through `c3a91e7b4d20`. A run in January 2026 has no completed version 1 month, so it posts nothing. A missed February and March are both credited by the April run.

## 7. Employee Details, authorization, and policy documents

Implemented in the working tree after `bf3dc1d`. Revision `b7e2c91a4d08` drops `nc_leave_hr_reviewer`. Revision `c3a91e7b4d20` leaves only earned leave at 24 days. Neither revision has been executed.

Leave stores the employee on `nc_employee_details` and reads `date_of_joining`, `last_working_date`, and `reporting_manager_user_id` from that row. `GET /api/1.0/leaves/employment` returns those values for the authenticated employee only. It does not write them. A null reporting manager stays null. There is no second manager table and no fallback to another relationship.

`POST /api/1.0/leaves/employees/{job_code}/joining-date` and `POST /api/1.0/leaves/employees/{job_code}/employment-dates` remain. Employee Details does not yet write or return these fields. `addEmployeeDetails`, `updatePersonalDetails`, and `viewPersonalDetails` cover name, date of birth, and profile fields only. Those leave routes stay until Employee Details provides the same writes and that replacement has been verified. Only an HR Admin, access level 5, can call them.

Employment status used by leave is `nc_employee_details.deleted`: false is active, and a null or true value is not an active employee. `nc_user.status` is returned as the stored integer. It is not a role name.

Central access levels live in `security.py`:

| accessLevel | Login label | Meaning |
|---|---|---|
| 1 | user | Employee |
| 2 | recruiter | Recruiter |
| 3 | admin | Organization Admin |
| 5 | hr_admin | HR Admin |
| any other integer | unsupported | No administrative permission |

`require_roles` reads `nc_user.accessLevel` for the token `member_id`. It does not read a request body or query parameter. `get_current_user` loads that row and rejects a login whose `deleted` flag is not false. `nc_user.status` is not an authorization flag. Organization Admin does not receive HR Admin. `PUT /api/1.0/users/{user_id}/access-level` lets an Organization Admin change another active user's level to 1, 2, 3, or 5, and records `updated_by`. HR leave routes use `require_roles(..., (HR_ADMIN,))` and the service locks the same user row again. Manager approval stays the snapshotted `assigned_approver_user_id`, copied from `reporting_manager_user_id` when the request is submitted. A manager does not need access level 5. New outbox events store HR recipients in `hr_admin_user_ids`. The worker still accepts a stored `hr_reviewer_user_ids` list when the new key is absent.

`GET /api/1.0/leaves/policy-documents` and `GET /api/1.0/leaves/policy-documents/{file_id}` list and read files from Google Drive. The caller must be an active employee or an HR Admin. PDF and DOCX text are extracted. A Google Doc is exported as DOCX before extraction. Trashed files are omitted. `modified_at` is the Drive modified timestamp. The extracted text is explanatory only. Entitlements, accrual, expiry, carry-forward, eligibility, and balances stay in the leave policy tables.

The Drive client is built only when both settings exist:

- `GOOGLE_DRIVE_POLICY_FOLDER_ID`: the Drive folder id.
- `GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE`: a path to a service-account JSON file. The file is not stored in this repository.

The account needs the Drive read-only scope `https://www.googleapis.com/auth/drive.readonly` and access to that folder. The process needs `google-api-python-client==2.202.0` and `google-auth==2.62.2`, pinned in `requirements.txt`. PDF extraction uses `PyPDF2==3.0.1`. DOCX extraction uses the standard library. If either setting is missing, the file is missing, or the Google libraries are not installed, the route returns 503 and does not invent a folder or a credential.

A future chatbot can call the authenticated leave routes. It must pass the Nucleus token and must not supply an employee id, a manager id, or an access level of its own. It must not calculate a balance or approve leave from the document text. No embedding index is created.

No scheduler is installed inside the API. The operator commands in section 6 remain the way to run allocation, accrual, year-end, notices, reminders, and the outbox worker. Point the host scheduler at `python -m workers.leave_monthly_accrual` for the monthly credit, and at the other commands for year-end, notices, reminders, and the outbox worker. Do not point them at production until `nucleus` has been upgraded through `c3a91e7b4d20` by an approved migration and an organization admin has assigned access level 5 to the HR users. The upfront command validates the year and posts no casual or sick credit.

### Employee Details contract still required

The Employee Details developer needs to own these writes on the existing `nc_employee_details` columns. Do not add a new table or a second manager column.

- `date_of_joining`, date, nullable.
- `last_working_date`, date, nullable, and still subject to `ck_nc_employee_details_employment_dates`.
- `reporting_manager_user_id`, UUID, nullable, foreign key to `nc_user.user_id`.
- `deleted`, the existing employment-active flag.

The write API should identify the employee by `job_code`, validate that the manager user exists and is not deleted, and allow only HR Admin (`accessLevel` 5). Organization Admin (`accessLevel` 3) is not that role. After that API exists and is verified, the two leave write routes can be removed and leave can keep reading the same columns. `viewPersonalDetails` should return the same four values so other modules do not need the leave write routes.
