"""
Script to create the database if it doesn't exist.
Run this before deploying or if you get "database does not exist" error.
"""
import os
import psycopg2
from psycopg2.extensions import ISOLATION_LEVEL_AUTOCOMMIT

# Get database URL from environment or use default
database_url = os.getenv(
    "DATABASE_URL", 
    "postgresql://anshuanshu:anshu1406@localhost:5432/postgres"
)

# Extract database name from URL
# Format: postgresql://user:pass@host:port/dbname
try:
    # Parse the URL to get components
    if database_url.startswith("postgresql://"):
        parts = database_url.replace("postgresql://", "").split("/")
        if len(parts) >= 2:
            db_name = parts[-1]
            # Connect to postgres database to create the target database
            conn_url = "/".join(parts[:-1]) + "/postgres"
            conn_url = "postgresql://" + conn_url
        else:
            print("Invalid DATABASE_URL format")
            exit(1)
    else:
        print("DATABASE_URL must start with postgresql://")
        exit(1)
    
    print(f"Connecting to PostgreSQL server...")
    print(f"Creating database: {db_name}")
    
    # Connect to postgres database (default database)
    conn = psycopg2.connect(conn_url)
    conn.set_isolation_level(ISOLATION_LEVEL_AUTOCOMMIT)
    cursor = conn.cursor()
    
    # Check if database exists
    cursor.execute(
        "SELECT 1 FROM pg_database WHERE datname = %s",
        (db_name,)
    )
    exists = cursor.fetchone()
    
    if exists:
        print(f"Database '{db_name}' already exists.")
    else:
        # Create database
        cursor.execute(f'CREATE DATABASE "{db_name}"')
        print(f"Database '{db_name}' created successfully!")
    
    cursor.close()
    conn.close()
    
except psycopg2.Error as e:
    print(f"Error: {e}")
    print("\nTroubleshooting:")
    print("1. Make sure PostgreSQL is running")
    print("2. Check your DATABASE_URL connection string")
    print("3. Verify username and password are correct")
    exit(1)
except Exception as e:
    print(f"Unexpected error: {e}")
    exit(1)

