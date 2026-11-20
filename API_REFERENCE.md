# Nucleus Backend API Reference

This document provides text-based API documentation for the current backend implementation.

- Base URL prefix: `/api/1.0`
- Auth type: Bearer JWT (`Authorization: Bearer <token>`) unless marked `Public`
- Content types:
  - `application/json` for standard request bodies
  - `multipart/form-data` for file upload endpoints

## Common Notes

- Many endpoints return dynamic dictionary payloads; shapes below reflect current behavior.
- Some response fields may include ORM objects directly in current code.
- Error payloads are normalized by centralized error handling (`status`, `code`, `message`, `path`, `request_id`, optional `details`).

---

## Root

### `GET /`
- **Auth:** Public
- **Request body:** None
- **Response:**
  - `message: str`

---

## User APIs

### `POST /user`
- **Auth:** Public
- **Request body (JSON):**
  - `member_email: string (email)`
- **Response (success):**
  - `status`
  - `member_email`
  - `access`
  - `firstName`
  - `lastName`
  - `member_id`
  - `access_token`

### `POST /userlogin`
- **Auth:** Public
- **Request body (JSON):**
  - `member_email: string (email)`
  - `member_password: string`
- **Response (success):**
  - `status`
  - `member_email`
  - `access`
  - `firstName`
  - `lastName`
  - `member_id`
  - `access_token`

### `POST /create-user`
- **Auth:** Required (admin expected by code)
- **Request body (JSON):**
  - `accessLevel: int`
  - `member_email: string (email)`
  - `member_password: string`
  - `firstName: string`
  - `lastName: string`
  - `status: int`
  - `crby: UUID (optional)`
  - `deleted: bool (optional)`
- **Response (success):**
  - `message`
  - `member_id`
  - `email`
  - `created_by`

---

## Employee Profile APIs

### `POST /addEmployeeDetails`
- **Auth:** Required
- **Request body (JSON):**
  - `firstName`, `middleName`, `lastName`
  - `dob` (datetime)
  - `gender`, `bloodGroup`, `maritalStatus`, `nationality`
  - `profilephotograph` (bool in current schema)
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `job_code`
- **Response (already exists):**
  - `message`

### `GET /viewPersonalDetails`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `data` object:
    - `job_code`, `employee_code`
    - `first_name`, `middle_name`, `last_name`, `full_name`
    - `dob`, `gender`, `blood_group`, `marital_status`, `nationality`
    - `profile_photograph`
    - `created_at`, `updated_at`

### `PUT /updatePersonalDetails`
- **Auth:** Required
- **Request body (JSON):**
  - same fields as `POST /addEmployeeDetails`
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `job_code`

---

## Contact Info APIs

### `POST /addcontactInfo`
- **Auth:** Required
- **Request body (JSON):**
  - `personal_email`
  - `mobile_number`
  - `alternate_contact_number`
  - current address:
    - `current_address_line1`, `current_address_line2`, `current_city`, `current_state`, `current_country`, `current_postal_code`
  - permanent address:
    - `permanent_address_line1`, `permanent_address_line2`, `permanent_city`, `permanent_state`, `permanent_country`, `permanent_postal_code`
  - emergency:
    - `emergency_contact_name`, `emergency_contact_relationship`, `emergency_contact_number`
  - `preferred_communication_language`
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `job_code`

### `PUT /updatecontactInfo`
- **Auth:** Required
- **Request body (JSON):**
  - same fields as `POST /addcontactInfo`
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `job_code`

### `GET /getcontactInfo`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `message`
  - `contactInfo` (list)

---

## Family Details APIs

### `POST /addFamilyDetails`
- **Auth:** Required
- **Request body (JSON):**
  - `full_name`
  - `relation_type`
  - `dob` (datetime)
  - `gender`
  - `dependent` (bool)
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `familyDetails_ID`

### `GET /getFamilyDetails`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `message`
  - `familyDetails`

### `PUT /updateFamilyDetails`
- **Auth:** Required
- **Request body (JSON):**
  - `tid`
  - `full_name`
  - `relation_type`
  - `dob`
  - `gender`
  - `dependent`
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `fd_id`

---

## Bank Details APIs

### `POST /addBankDetails`
- **Auth:** Required
- **Request body (JSON):**
  - `employee_code`
  - `bankName`
  - `accountNumber`
  - `uan_number`
  - `pan_number`
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `job_code`

### `POST /updateBankDetails`
- **Auth:** Required
- **Request body (JSON):**
  - same fields as `POST /addBankDetails`
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `job_code`

### `GET /getBankDetails`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `bankDetails` (list)

### `GET /getAllBankDetails`
- **Auth:** Required (recruiter/admin by code)
- **Request body:** None
- **Response (success):**
  - `status`
  - `message`
  - `bankDetails` (list)

---

## Compensation APIs

### `POST /addCompensationDetails`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `job_code`
  - `basic_salary`, `hra`, `special_allowance`, `bonus`
  - `pf`, `professional_tax`, `tds`, `net_pay`
- **Response (success):**
  - `status`
  - `message`
  - `updated_by_member_id`
  - `updated_details_for_job_code`

### `POST /updateCompensationDetails`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - same fields as `POST /addCompensationDetails`
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `job_code`

### `GET /getCompensationDetails`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `compensationDetails` (list)

### `GET /getMemberCompensationDetails`
- **Auth:** Required (recruiter/admin)
- **Request body:** Current code expects body model (`job_code`) even for GET.
- **Response (success):**
  - `status`
  - `compensationDetails` (list)

### `GET /compensation`
- **Auth:** Required
- **Query params:**
  - `employee_id` (optional; recruiter/admin only)
- **Response (success):**
  - `employee_id`
  - `employee_code`
  - pay components: `basic`, `hra`, `special_allowance`, `bonus`
  - deductions: `pf_employer`, `professional_tax`, `tds`
  - totals: `gross`, `net`
  - `generated_at`

---

## Job Posting APIs

### `GET /getJobPosting`
- **Auth:** Required
- **Request body:** None
- **Response:** list of job postings (raw ORM list in current code)

### `POST /createJobposting`
- **Auth:** Required (recruiter/admin)
- **Content-Type:** `multipart/form-data`
- **Form fields:**
  - `postingName`
  - `postingLocation`
  - `expRequired`
  - `lowestSalaryRange`
  - `highestSalaryRange`
  - `document` (file, required)
- **Response (success):**
  - `status`
  - `message`
  - `job_id`
  - `created_at`

### `PUT /inactivatePosting`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `job_id`
- **Response (success):**
  - `status`
  - `message`
  - `job_id`
  - `updated_by`

### `PUT /activatePosting`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `job_id`
- **Response (success):**
  - `status`
  - `message`
  - `job_id`
  - `updated_by`

---

## Referral APIs

### `POST /referral`
- **Auth:** Required
- **Content-Type:** `multipart/form-data`
- **Form fields:**
  - `job_id`, `name`, `emailID`, `domain`, `techStack`
  - `experience`, `familiarity`, `duration`
  - `comments` (optional)
  - `document` (optional file)
- **Response (success):**
  - `status`
  - `message`
  - `referenceID`
  - `referred_by`
  - `referred_byEmail`

### `POST /getReferredMembers`
- **Auth:** Required (recruiter/admin)
- **Content-Type:** `multipart/form-data`
- **Form fields:**
  - `job_id`
- **Response (success):**
  - `status`
  - `referenceDetails` (list)

### `PUT /updateReferralStatus`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `ref_id`
  - `status` (`Hired`, `Rejected`, `Shortlisted`)
- **Response (success):**
  - `status`
  - `referenceDetails` (ref_id)
  - `status changed to` (int)

---

## Client APIs

### `POST /addClientDetails`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `client_Name`, `client_mail`, `client_phone`
  - `client_address`, `client_country`, `client_industry`
  - `account_manager`
  - schema currently also contains extra bank-like fields
- **Response (success):**
  - `status`
  - `message`
  - `updated_by_member_id`

### `POST /updateClientStatus`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `client_code`
  - `status` (`active`/`inactive`)
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `client_code`

### `GET /getClient`
- **Auth:** Required
- **Request body/query:** current code expects model input with `client_code`.
- **Response (success):**
  - `status`
  - `clientDetails`

### `GET /getAllClientDetails`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `clientDetails` (list)

---

## Project APIs

### `POST /addProjectDetails`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `project_Name`
  - `project_status` (`Active`/`Inactive`)
  - `account_manager`
  - `project_lead` (UUID)
- **Response (success):**
  - `status`
  - `message`
  - `updated_by_member_id`

### `POST /updateProjectStatus`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `project_code`
  - `status` (`active`/`inactive`)
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `project_code`

### `GET /getProject`
- **Auth:** Required
- **Request body/query:** current code expects input model with `project_code`.
- **Response (success):**
  - `status`
  - `clientDetails` (project object)

### `GET /getAllProjectDetails`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `clientDetails` (project list)

---

## Job Details APIs

### `POST /addJobDetails`
- **Auth:** Required
- **Request body (JSON):**
  - `job_code`
  - `job_role`
  - `job_responsiblities`
  - `project_code`
  - `client_code`
- **Response (success):**
  - `status`
  - `message`
  - `member_id`
  - `job_TID`

### `PUT /inactivateJobRole`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `tid`
- **Response (success):**
  - `status`
  - `message`
  - `job_id`
  - `updated_by` (optional)

### `PUT /activateJobRole`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `tid`
- **Response (success):**
  - `status`
  - `message`
  - `job_id`
  - `updated_by` (optional)

### `PUT /updateJobCode`
- **Auth:** Required (recruiter/admin)
- **Request body (JSON):**
  - `job_code`
  - `tid`
- **Response (success):**
  - `status`
  - `message`
  - `job_id`
  - `updated_by`

### `GET /getJobDetails`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `message`
  - `jobDetails`

---

## Leave APIs

### `POST /createLeaves`
- **Auth:** Required (admin by role check)
- **Request body:** None
- **Response (success):**
  - `status`
  - `message`

### `GET /getLeavesCount`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `member_user_id`
  - `leavesDetails`

### `POST /getApplyLeaves`
- **Auth:** Required
- **Request body (JSON):**
  - `leave_request_code` (present in schema)
  - `leave_type`
  - `leave_count`
  - `leave_comment`
  - `status`
- **Response (success):**
  - `status`
  - `message`

### `POST /updateLeaves`
- **Auth:** Required
- **Request body (JSON):**
  - `leave_code`
  - `status` (`Approve` or other for reject path)
- **Response (success):**
  - `status`
  - `leave_code`
  - `updatedLeaveStatus`

---

## Payslip APIs

### `POST /addPayslip`
- **Auth:** Required
- **Request body (JSON):**
  - `job_code`
  - `payslip_name`
  - `payslip_status` (currently ignored and forced active in code)
  - `payslip_month`
  - `payslip_year`
  - `payslip_file_path`
  - `created_by` (present in schema; created_by is also set from token)
- **Response (success):**
  - `status`
  - `message`
  - `payslip_code`

### `GET /getPayslip`
- **Auth:** Required
- **Request body:** None
- **Response (success):**
  - `status`
  - `message`
  - `payslips`

### `GET /downloadFile`
- **Auth:** Required
- **Query params:**
  - `file_path` (absolute or project-relative path)
- **Response:**
  - file download stream (`application/octet-stream`)
- **Possible errors:**
  - `403` out-of-root path
  - `404` file not found
  - `400` invalid path

---

## Leave management

All leave routes use the prefix `/api/1.0` and require a bearer token. The token user must be an active `nc_user` (`deleted` is false). The only leave category accepted by request, adjustment, and report filters is `EL`. A body or query that names `CL` or `SL` is rejected.

Employees read and submit only their own leave. The reporting manager is copied from `nc_employee_details.reporting_manager_user_id` when the request is submitted. A manager decision is allowed only for that snapshotted approver. HR routes require `accessLevel` 5. Organization Admin (`accessLevel` 3) is not HR. An employee cannot change `date_of_joining`, `last_working_date`, or `reporting_manager_user_id` through these routes.

### Employee

- `GET /leaves/balances`
- `POST /leaves/requests`
- `GET /leaves/requests`
- `GET /leaves/requests/{leave_request_code}`
- `POST /leaves/requests/{leave_request_code}/cancellations`
- `GET /leaves/approvals`
- `POST /leaves/requests/{leave_request_code}/decision`
- `GET /leaves/employment`
- `GET /leaves/policy-documents`
- `GET /leaves/policy-documents/{file_id}` (extracted text)
- `GET /leaves/policy-documents/{file_id}/file` (original file, inline)
- `GET /leaves/policy-documents/{file_id}/download` (original file, attachment)

### HR Admin, access level 5

- `POST /leaves/requests/exceptions`
- `POST /leaves/requests/{leave_request_code}/hr-decision`
- `POST /leaves/requests/{leave_request_code}/hr-reverse`
- `POST /leaves/requests/{leave_request_code}/hr-cancellations`
- `POST /leaves/policy-versions`
- `PATCH /leaves/policy/current`
- `GET /leaves/holidays`
- `POST /leaves/holidays`
- `POST /leaves/holidays/{holiday_id}/corrections`
- `POST /leaves/employees/{job_code}/joining-date`
- `POST /leaves/employees/{job_code}/employment-dates`
- `POST /leaves/adjustments`
- `GET /leaves/reports/balances`, `/leaves/reports/requests`, `/leaves/reports/ledger`, and the matching `.csv` routes

Interactive request and response schemas are the generated OpenAPI document. Balances change only through the leave ledger. A notification is written to the outbox in the same transaction as the leave change and is delivered later by `python -m services.leave.commands outbox-worker`.

## Optional: Swagger/OpenAPI UI

If you run the service with Uvicorn, FastAPI auto-generates interactive docs:

- Swagger UI: `/docs`
- ReDoc: `/redoc`
- OpenAPI JSON: `/openapi.json`

