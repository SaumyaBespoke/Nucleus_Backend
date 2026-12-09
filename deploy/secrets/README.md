# deploy/secrets

Credential files for the production stack (for example a Google service-account JSON or the
AWS RDS CA bundle). Everything in this folder except this README is git-ignored and excluded
from Docker build contexts.

The folder is mounted read-only into the `api` container at `/run/nucleus-secrets`. Refer to
files by that path in `deploy/api.env`, for example
`GOOGLE_DRIVE_SERVICE_ACCOUNT_FILE=/run/nucleus-secrets/drive-service-account.json`.

On the server, give the folder to the container user (uid 10001) and keep it private:
`sudo chown -R 10001:10001 deploy/secrets && sudo chmod 700 deploy/secrets && sudo chmod 600 deploy/secrets/*.json`.
