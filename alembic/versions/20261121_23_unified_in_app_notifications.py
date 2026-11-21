"""Extend nc_notification for HRMS-wide in-app inbox.

Revision ID: 20261121_23
Revises: 20261121_22

Adds module, destination, and resource_key; allows non-outbox producers
(employee_details, payroll) while preserving LMS outbox delivery.
Does not create a second notification table.

DESTRUCTIVE DOWNGRADE: ``downgrade()`` deletes non-LMS notification rows
(payroll and employee_details) and every row with ``outbox_id IS NULL``
before restoring the leave-only schema. Restoring a database backup is
required if that inbox data must be recovered. Prefer ``upgrade`` only;
do not downgrade a database that already contains application data.
"""

from alembic import op
import sqlalchemy as sa


revision = "20261121_23"
down_revision = "20261121_22"
branch_labels = None
depends_on = None

_MODULES = ("lms", "payroll", "employee_details")
_MODULE_SQL = ", ".join(f"'{name}'" for name in _MODULES)


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("nc_notification"):
        return
    columns = {column["name"] for column in inspector.get_columns("nc_notification")}

    if "module" not in columns:
        op.add_column(
            "nc_notification",
            sa.Column(
                "module",
                sa.String(length=32),
                nullable=False,
                server_default="lms",
            ),
        )
    if "destination" not in columns:
        op.add_column(
            "nc_notification",
            sa.Column("destination", sa.String(length=255), nullable=True),
        )
    if "resource_key" not in columns:
        op.add_column(
            "nc_notification",
            sa.Column("resource_key", sa.String(length=150), nullable=True),
        )

    # Allow direct (non-outbox) inserts for payroll and employee_details.
    op.alter_column(
        "nc_notification",
        "outbox_id",
        existing_type=sa.UUID(as_uuid=True),
        nullable=True,
    )

    existing_checks = {
        constraint["name"]
        for constraint in inspector.get_check_constraints("nc_notification")
    }
    if "ck_nc_notification_type" in existing_checks:
        op.drop_constraint("ck_nc_notification_type", "nc_notification", type_="check")
    if "ck_nc_notification_module" not in existing_checks:
        op.create_check_constraint(
            "ck_nc_notification_module",
            "nc_notification",
            f"module IN ({_MODULE_SQL})",
        )

    # Dedupe key for non-outbox (and optional LMS) producers.
    op.execute(
        sa.text(
            "CREATE UNIQUE INDEX IF NOT EXISTS "
            "uq_nc_notification_recipient_type_resource "
            "ON nc_notification (recipient_user_id, notification_type, resource_key) "
            "WHERE resource_key IS NOT NULL"
        )
    )

    # Existing leave rows stay module=lms via server_default / backfill.
    op.execute(
        sa.text(
            "UPDATE nc_notification SET module = 'lms' "
            "WHERE module IS NULL OR module = ''"
        )
    )


def downgrade() -> None:
    # DESTRUCTIVE: deletes payroll/employee_details (and any other non-leave)
    # inbox rows, then deletes every direct (outbox_id IS NULL) notification.
    # Recover that data only from a pre-downgrade backup.
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("nc_notification"):
        return
    op.execute(sa.text("DROP INDEX IF EXISTS uq_nc_notification_recipient_type_resource"))
    existing_checks = {
        constraint["name"]
        for constraint in inspector.get_check_constraints("nc_notification")
    }
    if "ck_nc_notification_module" in existing_checks:
        op.drop_constraint("ck_nc_notification_module", "nc_notification", type_="check")

    # Restore leave-only type check for rows that still use leave event names.
    leave_types = (
        "'leave_submitted', 'leave_approved', 'leave_rejected', "
        "'leave_cancelled', 'leave_hr_override', 'leave_accrued', "
        "'leave_expiry_upcoming', 'leave_approval_reminder'"
    )
    # Permanent data loss for non-leave notification_type values.
    op.execute(
        sa.text(
            "DELETE FROM nc_notification "
            f"WHERE notification_type NOT IN ({leave_types})"
        )
    )
    op.create_check_constraint(
        "ck_nc_notification_type",
        "nc_notification",
        f"notification_type IN ({leave_types})",
    )

    # Direct notifications cannot survive outbox_id NOT NULL.
    op.execute(sa.text("DELETE FROM nc_notification WHERE outbox_id IS NULL"))
    op.alter_column(
        "nc_notification",
        "outbox_id",
        existing_type=sa.UUID(as_uuid=True),
        nullable=False,
    )

    columns = {column["name"] for column in inspector.get_columns("nc_notification")}
    if "resource_key" in columns:
        op.drop_column("nc_notification", "resource_key")
    if "destination" in columns:
        op.drop_column("nc_notification", "destination")
    if "module" in columns:
        op.drop_column("nc_notification", "module")
