from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from database import DATABASE_URL, Base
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
import models.payslip  # noqa: F401
import models.emergencyContact  # noqa: F401
import models.education  # noqa: F401
import models.previousEmployment  # noqa: F401
import models.nominee  # noqa: F401
import models.employeeDocument  # noqa: F401
import models.profileChange  # noqa: F401

config = context.config
config.set_main_option("sqlalchemy.url", DATABASE_URL.replace("%", "%%"))

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
