"""
Migration script to add auto-incrementing user_code sequence.
Run this once to update existing database.
"""
import os
from sqlalchemy import create_engine, text
from database import DATABASE_URL

def migrate_user_code():
    """Add sequence for user_code and update existing records"""
    engine = create_engine(DATABASE_URL)
    
    with engine.connect() as conn:
        try:
            # Start transaction
            trans = conn.begin()
            
            # Check if sequence already exists
            result = conn.execute(text(
                "SELECT EXISTS(SELECT 1 FROM pg_sequences WHERE sequencename = 'user_code_seq')"
            ))
            sequence_exists = result.scalar()
            
            if not sequence_exists:
                # Create sequence starting from 1
                conn.execute(text("CREATE SEQUENCE user_code_seq START 1 INCREMENT 1"))
                print("Sequence 'user_code_seq' created.")
            else:
                print("Sequence 'user_code_seq' already exists.")
            
            # Get the maximum user_code value (if any records exist)
            result = conn.execute(text("SELECT MAX(user_code) FROM nc_user"))
            max_code = result.scalar()
            
            if max_code is None:
                # No records, sequence starts at 1
                next_val = 1
            else:
                # Set sequence to continue from max + 1
                next_val = max_code + 1
                conn.execute(text(f"SELECT setval('user_code_seq', {next_val}, false)"))
                print(f"Sequence set to continue from {next_val}.")
            
            # Set default value for user_code column
            conn.execute(text(
                "ALTER TABLE nc_user ALTER COLUMN user_code SET DEFAULT nextval('user_code_seq')"
            ))
            print("Default value set for user_code column.")
            
            # Update any NULL user_code values
            conn.execute(text(
                "UPDATE nc_user SET user_code = nextval('user_code_seq') WHERE user_code IS NULL"
            ))
            updated = conn.execute(text("SELECT COUNT(*) FROM nc_user WHERE user_code IS NULL")).scalar()
            if updated > 0:
                print(f"Updated {updated} records with NULL user_code.")
            
            # Make column NOT NULL if it isn't already
            conn.execute(text(
                "ALTER TABLE nc_user ALTER COLUMN user_code SET NOT NULL"
            ))
            print("user_code column set to NOT NULL.")
            
            # Commit transaction
            trans.commit()
            print("\n✅ Migration completed successfully!")
            print(f"Next user_code will be: {next_val}")
            
        except Exception as e:
            trans.rollback()
            print(f"❌ Error during migration: {e}")
            raise

if __name__ == "__main__":
    print("Starting user_code migration...")
    migrate_user_code()

