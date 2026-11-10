# Deployment Guide

## Database Setup

### For Local Development:

Start the development database from the repository root:

```powershell
docker compose -f compose.dev.yml up -d
```

Copy `.env.example` to `.env` first. `compose.dev.yml` creates the `nucleus` database from `POSTGRES_DB` and stores it in a Docker volume. The API runs on the host and connects through `DATABASE_URL` at `localhost`.

### For Production/Deployment:

#### Option 1: Create Database Manually

Connect to your PostgreSQL server and create the database:

```sql
CREATE DATABASE nucleus;
```

#### Option 2: Using Environment Variables

Set the `DATABASE_URL` environment variable with your production database connection string:

```bash
export DATABASE_URL="postgresql://username:password@host:port/nucleus"
```

#### Option 3: Platform-Specific Instructions

**Heroku:**

1. Add PostgreSQL addon: `heroku addons:create heroku-postgresql:hobby-dev`
2. Heroku automatically sets `DATABASE_URL` environment variable
3. The database will be created automatically

**AWS RDS:**

1. Create RDS PostgreSQL instance
2. Set `DATABASE_URL` environment variable:
   ```
   DATABASE_URL="postgresql://username:password@your-rds-endpoint:5432/nucleus"
   ```
3. Connect to RDS and create database:
   ```sql
   CREATE DATABASE nucleus;
   ```

**Docker:**

Local development uses `compose.dev.yml` for PostgreSQL only. Set `DATABASE_URL` in `.env` to `localhost` and the port in `POSTGRES_PORT`. Do not put a real password in Compose or in this document. A production host supplies its own `DATABASE_URL`; this Compose file is not a production deployment.

**Railway/Render/Fly.io:**

1. Add PostgreSQL service
2. The platform will provide `DATABASE_URL` automatically
3. Make sure to create the database if it's not auto-created

## Environment Variables

Create a `.env` file (for local) or set these in your deployment platform:

```env
DATABASE_URL=postgresql://username:password@host:port/nucleus
JWT_SECRET=your-secret-key-change-in-production
JWT_ALGORITHM=HS256
JWT_EXP_MINUTES=30
```

## Database schema

Alembic owns schema changes. Starting the API does not create, alter, or drop tables.

This repository does not contain a deployment pipeline. Before starting a new application version, run migrations explicitly from the repository root with `DATABASE_URL` pointing at the target database:

```bash
python -m alembic upgrade head
```

`python -m alembic upgrade head` applies only revisions that the target database has not recorded. Run it on a new or reset database before the API starts. A database already stamped at revision `6653aefa3eac` already has the initial schema, so that command does not run the initial migration again. Do not downgrade a database that already contains application data.

There is no automatic migration step in this repository. Whatever starts the application in production has to run the command above as a separate step first.

## Troubleshooting

### Error: "database nucleus does not exist"

**Solution:** Create the database first:

```sql
CREATE DATABASE nucleus;
```

### Error: "connection refused"

**Solution:**

- Check if PostgreSQL is running
- Verify the connection string (host, port, credentials)
- Check firewall/security group settings

### Error: "authentication failed"

**Solution:**

- Verify username and password in `DATABASE_URL`
- Check PostgreSQL user permissions
