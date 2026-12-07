"""Notify the owner when an external writer publishes a cloud payslip."""

from alembic import op

revision = "20261207_31"
down_revision = "20261207_30"
branch_labels = None
depends_on = None

_CONSTRAINT = "ck_nc_notification_module"
_EXISTING_MODULES = "module IN ('lms', 'payroll', 'employee_details')"


def upgrade() -> None:
    op.drop_constraint(_CONSTRAINT, "nc_notification", type_="check")
    op.create_check_constraint(
        _CONSTRAINT, "nc_notification", "module IN ('lms', 'payroll', 'employee_details', 'payslip')"
    )
    op.execute("""
        CREATE FUNCTION public.notify_payslip_available() RETURNS trigger
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
        DECLARE
            locator text;
        BEGIN
            IF NEW.lifecycle_status <> 'published' OR NEW.job_code IS NULL
                OR NEW.pay_period IS NULL
                OR NEW.pay_period !~ '^[0-9]{4}-(0[1-9]|1[0-2])$'
                OR nullif(NEW.payslip_file_path, '') IS NOT NULL
            THEN
                RETURN NEW;
            END IF;

            CASE NEW.payslip_storage_provider
                WHEN 'google_drive' THEN locator := nullif(btrim(NEW.payslip_drive_file_id), '');
                WHEN 's3' THEN
                    IF nullif(btrim(NEW.payslip_s3_object_key), '') IS NOT NULL THEN
                        locator := NEW.payslip_s3_object_key;
                    END IF;
                ELSE RETURN NEW;
            END CASE;
            IF locator IS NULL THEN
                RETURN NEW;
            END IF;

            IF TG_OP = 'UPDATE' THEN
                IF ROW(OLD.lifecycle_status, OLD.job_code, OLD.pay_period, OLD.version,
                       OLD.payslip_storage_provider, OLD.payslip_drive_file_id,
                       OLD.payslip_s3_object_key, nullif(OLD.payslip_file_path, ''))
                   IS NOT DISTINCT FROM
                   ROW(NEW.lifecycle_status, NEW.job_code, NEW.pay_period, NEW.version,
                       NEW.payslip_storage_provider, NEW.payslip_drive_file_id,
                       NEW.payslip_s3_object_key, nullif(NEW.payslip_file_path, ''))
                THEN
                    RETURN NEW;
                END IF;
            END IF;

            IF EXISTS (
                SELECT 1 FROM public.nc_payslip newer
                WHERE newer.job_code = NEW.job_code
                  AND newer.pay_period = NEW.pay_period
                  AND newer.lifecycle_status = 'published'
                  AND newer.version > NEW.version
            ) THEN
                RETURN NEW;
            END IF;

            INSERT INTO public.nc_notification (
                notification_id, recipient_user_id, module, notification_type,
                title, body, resource_key, destination
            )
            SELECT gen_random_uuid(), recipient.user_id, 'payslip', 'payslip_available',
                'Payslip available',
                'Your payslip for ' || to_char(to_date(NEW.pay_period, 'YYYY-MM'), 'FMMonth YYYY')
                    || ' is available in My Payslips.',
                concat(NEW.payslip_code, ':', NEW.pay_period, ':', NEW.version, ':',
                    md5(concat(NEW.payslip_storage_provider, ':', locator))),
                '/dashboard?open=time-payroll&view=payslips'
            FROM public.nc_user recipient
            WHERE recipient.user_id = NEW.job_code AND recipient.deleted IS FALSE
            ON CONFLICT (recipient_user_id, notification_type, resource_key)
                WHERE resource_key IS NOT NULL DO NOTHING;
            RETURN NEW;
        END
        $$
    """)
    op.execute("REVOKE ALL ON FUNCTION public.notify_payslip_available() FROM PUBLIC")
    op.execute("""
        CREATE TRIGGER notify_payslip_available
        AFTER INSERT OR UPDATE OF job_code, pay_period, lifecycle_status, version,
            payslip_storage_provider, payslip_drive_file_id, payslip_s3_object_key, payslip_file_path
        ON public.nc_payslip
        FOR EACH ROW EXECUTE FUNCTION public.notify_payslip_available()
    """)


def downgrade() -> None:
    op.execute("DROP TRIGGER notify_payslip_available ON public.nc_payslip")
    op.execute("DROP FUNCTION public.notify_payslip_available()")
    op.drop_constraint(_CONSTRAINT, "nc_notification", type_="check")
    op.create_check_constraint(_CONSTRAINT, "nc_notification", _EXISTING_MODULES)
