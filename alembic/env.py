
from logging.config import fileConfig

from alembic import context

from database import DATABASE_URL, Base

# Import all model modules so their tables are registered in Base.metadata.
import models.user  # noqa: F401
import models.job_posting  # noqa: F401
import models.referral  # noqa: F401
import models.employeeDetails  # noqa: F401
import models.contactinfo  # noqa: F401
import models.familyDetails  # noqa: F401
import models.identificationDetails  # noqa: F401
import models.onlinePresence  # noqa: F401
import models.bankDetails  # noqa: F401
import models.compensationDetails  # noqa: F401
import models.project  # noqa: F401
import models.client  # noqa: F401
import models.jobDetails  # noqa: F401
import models.leaves  # noqa: F401
import models.payroll.audit  # noqa: F401
import models.payroll.notifications  # noqa: F401
import models.payroll.payslip_lines  # noqa: F401
import models.payroll.payslips  # noqa: F401
import models.payroll.runs  # noqa: F401
import models.payroll.tax  # noqa: F401
import models.ai_confirmation  # noqa: F401

# Employee Details module models
import models.emergencyContact  # noqa: F401
import models.education  # noqa: F401
import models.previousEmployment  # noqa: F401
import models.nominee  # noqa: F401
import models.employeeDocument  # noqa: F401
import models.profileChange  # noqa: F401
import models.employee_removal  # noqa: F401


config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in offline mode."""
    context.configure(
        url=DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def _run_online(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
    )
    context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations using the application's database engine."""
    connection = config.attributes.get("connection")

    if connection is None:
        from database import engine

        with engine.begin() as connection:
            _run_online(connection)
        return

    _run_online(connection)


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
