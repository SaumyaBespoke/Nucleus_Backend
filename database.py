import os

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

load_dotenv()

# Database connection
# DATABASE_URL must be configured in the environment or .env file.
DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise RuntimeError(
        "DATABASE_URL is not configured. "
        "Set it in the environment or .env file."
    )

# JWT Configuration
# There is no default: a missing secret would let anyone forge tokens with a
# known string. The application refuses to start instead.
JWT_SECRET = (os.getenv("JWT_SECRET") or "").strip()
if not JWT_SECRET:
    raise RuntimeError(
        "JWT_SECRET is not configured. "
        "Set a long random value in the environment or .env file."
    )
JWT_ALGORITHM = os.getenv("JWT_ALGORITHM", "HS256")
JWT_EXP_MINUTES = os.getenv("JWT_EXP_MINUTES", "30")



def _env_int(name: str, default: int, minimum: int = 0) -> int:
    """An integer setting from the environment; a missing or invalid value uses the default."""
    try:
        value = int(str(os.getenv(name, "")).strip() or default)
    except ValueError:
        return default
    return max(minimum, value)


def engine_options(url: str) -> dict:
    """Connection-pool and connection settings (H-07), all overridable from the environment.

    Defaults keep local development working unchanged. Production can set:
      DB_POOL_SIZE (5), DB_MAX_OVERFLOW (5), DB_POOL_TIMEOUT_SECONDS (10),
      DB_POOL_RECYCLE_SECONDS (1800), DB_CONNECT_TIMEOUT_SECONDS (10),
      DB_STATEMENT_TIMEOUT_MS (0 = no limit; migrations and reports run on this engine),
      DB_SSLMODE (unset; e.g. "require" or "verify-full") and DB_SSLROOTCERT.
    """
    options = {
        # Test a pooled connection before use: a connection dropped by the server or a
        # proxy after an idle period is replaced instead of failing the request.
        "pool_pre_ping": True,
        "pool_recycle": _env_int("DB_POOL_RECYCLE_SECONDS", 1800),
    }
    if url.startswith("postgresql"):
        options.update(
            pool_size=_env_int("DB_POOL_SIZE", 5, minimum=1),
            max_overflow=_env_int("DB_MAX_OVERFLOW", 5),
            pool_timeout=_env_int("DB_POOL_TIMEOUT_SECONDS", 10, minimum=1),
        )
        connect_args: dict = {"connect_timeout": _env_int("DB_CONNECT_TIMEOUT_SECONDS", 10, minimum=1)}
        statement_ms = _env_int("DB_STATEMENT_TIMEOUT_MS", 0)
        if statement_ms > 0:
            connect_args["options"] = f"-c statement_timeout={statement_ms}"
        sslmode = (os.getenv("DB_SSLMODE") or "").strip()
        if sslmode:
            connect_args["sslmode"] = sslmode
        sslrootcert = (os.getenv("DB_SSLROOTCERT") or "").strip()
        if sslrootcert:
            connect_args["sslrootcert"] = sslrootcert
        options["connect_args"] = connect_args
    return options


engine = create_engine(DATABASE_URL, **engine_options(DATABASE_URL))

SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    bind=engine,
)

Base = declarative_base()


def get_db():
    """Dependency to get database session."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()