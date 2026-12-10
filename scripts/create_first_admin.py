"""Create the first Super Admin interactively after applying migrations."""

import sys
from getpass import getpass

from pydantic import EmailStr, TypeAdapter, ValidationError
from sqlalchemy import func, select, text
from sqlalchemy.exc import SQLAlchemyError

import security
from database import SessionLocal
from models.user import nc_user
from services.people_admin import MIN_PASSWORD_LENGTH

# Namespace and operation IDs for this PostgreSQL transaction lock.
BOOTSTRAP_LOCK = (774039, 1)


def create_first_admin(session, *, email, first_name, last_name, password):
    email = str(TypeAdapter(EmailStr).validate_python(email.strip())).lower()
    first_name, last_name = first_name.strip(), last_name.strip()
    if not all(1 <= len(value) <= 50 for value in (email, first_name, last_name)):
        raise ValueError("Email, first name and last name must fit the login fields.")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise ValueError(f"Use a password of at least {MIN_PASSWORD_LENGTH} characters.")

    session.execute(
        text("SELECT pg_advisory_xact_lock(:namespace, :operation)"),
        dict(zip(("namespace", "operation"), BOOTSTRAP_LOCK)),
    )
    active_admin = select(nc_user.user_id).where(
        nc_user.accessLevel == security.ORGANIZATION_ADMIN,
        nc_user.deleted.is_(False),
    ).limit(1)
    if session.scalar(active_admin) is not None:
        raise ValueError("An active Super Admin already exists.")
    existing_email = select(nc_user.user_id).where(func.lower(nc_user.emailID) == email).limit(1)
    if session.scalar(existing_email) is not None:
        raise ValueError("A login already uses this email.")

    session.add(nc_user(
        emailID=email,
        firstName=first_name,
        lastName=last_name,
        password=security.hash_password(password),
        accessLevel=security.ORGANIZATION_ADMIN,
        status=1,
        deleted=False,
    ))


def main():
    if not sys.stdin.isatty():
        print("Run this command from an interactive terminal.", file=sys.stderr)
        return 1
    try:
        email = input("Work email: ")
        first_name = input("First name: ")
        last_name = input("Last name: ")
        password = getpass("Password: ")
        if password != getpass("Confirm password: "):
            raise ValueError("Passwords do not match.")
        with SessionLocal.begin() as session:
            create_first_admin(
                session, email=email, first_name=first_name, last_name=last_name, password=password
            )
    except (KeyboardInterrupt, EOFError):
        print("\nSetup cancelled.", file=sys.stderr)
        return 1
    except ValidationError:
        print("Enter a valid work email.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 1
    except SQLAlchemyError:
        print("Database setup failed. Check the connection and Alembic revision.", file=sys.stderr)
        return 1
    print("Super Admin created.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
