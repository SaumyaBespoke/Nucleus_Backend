-- Read-only preview of duplicate retirement for revision b7e3c1a09f21.
-- Run this while the database is still at revision 6653aefa3eac, before upgrade.
-- The migration prints this same ranking and then marks older active rows
-- deleted. This script does not write, lock rows for update, or call nextval.
--
-- Ranking: crdate_time DESC NULLS LAST, tid DESC
-- An active row has deleted IS NOT TRUE, so a NULL deleted flag is active.
-- nc_bank_details has no deleted column in revision 6653aefa3eac. Every bank
-- row is active in this preview. The upgrade adds deleted = FALSE and then
-- uses the same ranking.
--
-- affected employees are employee_code values in the result.
-- duplicate groups are (source_table, job_code, group_key).
-- keep_active is the row that remains active.
-- mark_deleted is the older active row the migration will mark deleted = TRUE.

WITH contact_ranked AS (
    SELECT
        tid,
        employee_code,
        job_code,
        ''::text AS group_key,
        crdate_time,
        row_number() OVER (
            PARTITION BY job_code
            ORDER BY crdate_time DESC NULLS LAST, tid DESC
        ) AS rn,
        count(*) OVER (PARTITION BY job_code) AS group_size
    FROM nc_contact_details
    WHERE deleted IS NOT TRUE
),
bank_ranked AS (
    SELECT
        tid,
        employee_code,
        job_code,
        ''::text AS group_key,
        crdate_time,
        row_number() OVER (
            PARTITION BY job_code
            ORDER BY crdate_time DESC NULLS LAST, tid DESC
        ) AS rn,
        count(*) OVER (PARTITION BY job_code) AS group_size
    FROM nc_bank_details
),
online_ranked AS (
    SELECT
        tid,
        employee_code,
        job_code,
        ''::text AS group_key,
        crdate_time,
        row_number() OVER (
            PARTITION BY job_code
            ORDER BY crdate_time DESC NULLS LAST, tid DESC
        ) AS rn,
        count(*) OVER (PARTITION BY job_code) AS group_size
    FROM nc_online_presence
    WHERE deleted IS NOT TRUE
),
identification_ranked AS (
    SELECT
        tid,
        employee_code,
        job_code,
        id_type::text AS group_key,
        crdate_time,
        row_number() OVER (
            PARTITION BY job_code, id_type
            ORDER BY crdate_time DESC NULLS LAST, tid DESC
        ) AS rn,
        count(*) OVER (PARTITION BY job_code, id_type) AS group_size
    FROM nc_identification
    WHERE deleted IS NOT TRUE
),
report AS (
    SELECT
        'nc_contact_details'::text AS source_table,
        employee_code,
        job_code,
        group_key,
        tid,
        crdate_time,
        rn,
        group_size,
        CASE WHEN rn = 1 THEN 'keep_active' ELSE 'mark_deleted' END AS action
    FROM contact_ranked
    WHERE group_size > 1
    UNION ALL
    SELECT
        'nc_bank_details'::text,
        employee_code,
        job_code,
        group_key,
        tid,
        crdate_time,
        rn,
        group_size,
        CASE WHEN rn = 1 THEN 'keep_active' ELSE 'mark_deleted' END
    FROM bank_ranked
    WHERE group_size > 1
    UNION ALL
    SELECT
        'nc_online_presence'::text,
        employee_code,
        job_code,
        group_key,
        tid,
        crdate_time,
        rn,
        group_size,
        CASE WHEN rn = 1 THEN 'keep_active' ELSE 'mark_deleted' END
    FROM online_ranked
    WHERE group_size > 1
    UNION ALL
    SELECT
        'nc_identification'::text,
        employee_code,
        job_code,
        group_key,
        tid,
        crdate_time,
        rn,
        group_size,
        CASE WHEN rn = 1 THEN 'keep_active' ELSE 'mark_deleted' END
    FROM identification_ranked
    WHERE group_size > 1
)
SELECT
    source_table,
    employee_code,
    job_code,
    group_key,
    tid,
    crdate_time,
    rn,
    group_size,
    action
FROM report
ORDER BY source_table, employee_code, job_code, group_key, rn, tid
