from logging.config import fileConfig

from alembic import context

from database import DATABASE_URL, Base
import models.user
import models.job_posting
import models.referral
import models.employeeDetails
import models.contactinfo
import models.familyDetails
import models.identificationDetails
import models.onlinePresence
import models.bankDetails
import models.compensationDetails
import models.project
import models.client
import models.jobDetails
import models.leaves
import models.payslip

# This is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically.
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# Same model modules the application imports before creating tables.
# Imported here for metadata registration only.
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    context.configure(
        url=DATABASE_URL,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def _run_online(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    A caller supplies an open connection on ``config.attributes['connection']``
    and commits it. That path does not open ``database.engine``. A normal
    Alembic command uses ``database.engine``, which follows ``DATABASE_URL``.
    ``engine.begin()`` commits the migration. ``engine.connect()`` would roll
    the transaction back when the connection closes.
    """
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
