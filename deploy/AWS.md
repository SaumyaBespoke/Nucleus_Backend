# Deploy Nucleus on one EC2 host

The AWS stack is separate from the single-environment stack in
[compose.prod.yml](compose.prod.yml). One shared project owns Caddy, PostgreSQL
and the Docker networks. Each app project runs its own API, web app and scheduler,
and writes employee uploads to its own volume. This topology uses self-managed
PostgreSQL on encrypted EBS.

## Prepare the host and accounts

1. Launch the approved EC2 host with encrypted EBS and SSM managed-node access.
   Install Docker Engine, Compose, AWS CLI and Bash. Allow public TCP 80 and 443
   and keep the database and app ports private. Point both DNS names at the EC2
   address. Use the selected host architecture when building the release.
2. Install a reviewed backend checkout at /opt/nucleus/nucleus_be. Keep the
   checkout, deployment commands, /etc/nucleus and Docker access restricted to
   deployment administrators. Run host commands from an administrative SSM session.
3. Create private immutable ECR repositories nucleus-api and nucleus-web,
   private document storage per environment and a private backup bucket. Use
   the EC2 instance role for ECR pulls and scoped S3 and Secrets Manager access.
   Send host and application logs to the appropriate CloudWatch groups.

## Load configuration

Create /etc/nucleus and its dev, prod and per-environment credentials
directories. Keep files private. Retrieve runtime credentials from Secrets
Manager and keep key values out of Git. Files required on EC2:

| File | Settings |
| --- | --- |
| /etc/nucleus/aws.env | Trusted shell assignments for AWS_ACCOUNT_ID, AWS_REGION and BACKUP_BUCKET |
| /etc/nucleus/shared.env | From [aws.shared.env.example](aws.shared.env.example) |
| /etc/nucleus/postgres.env | POSTGRES_USER=postgres, POSTGRES_DB=postgres and a generated POSTGRES_PASSWORD |
| /etc/nucleus/dev/stack.env and /etc/nucleus/prod/stack.env | One unquoted PUBLIC_URL=https://your-environment-hostname line in each |
| /etc/nucleus/<target>/api.env | See [api.env.example](api.env.example). Include DATABASE_URL for this layout and generate separate signing and encryption keys |
| /etc/nucleus/<target>/web.env | See [web.env.example](web.env.example). Supply a separate NEXTAUTH_SECRET per environment and OAuth values if used |

Use DATABASE_URL=postgresql+psycopg2://nucleus_dev:PASSWORD@postgres:5432/nucleus_dev
for Dev and use the nucleus_prod role and database for Prod. Use URL-safe passwords
or percent-encode them. If mounting Drive JSON credentials, give UID 10001
read access inside the API container at /run/nucleus-secrets. Set the two different
Google callback URLs when using Google sign-in. Set the approved
LEAVE_ACCRUAL_START_PERIOD before enabling accrual.

## Initialise shared PostgreSQL and Caddy

Run from /opt/nucleus/nucleus_be. The example CIDRs for the allowlists must be
replaced. Keep Prod restricted to the pilot audience until go-live.

~~~bash
infra() {
  docker compose --env-file /etc/nucleus/shared.env -f deploy/compose.aws-shared.yml "$@"
}
infra config --quiet
infra up -d --wait postgres
infra exec postgres psql -v ON_ERROR_STOP=1 -U postgres -d postgres
~~~

~~~sql
CREATE ROLE nucleus_dev LOGIN;
\password nucleus_dev
CREATE ROLE nucleus_prod LOGIN;
\password nucleus_prod
CREATE DATABASE nucleus_dev OWNER nucleus_dev;
CREATE DATABASE nucleus_prod OWNER nucleus_prod;
REVOKE CONNECT ON DATABASE nucleus_dev, nucleus_prod FROM PUBLIC;
GRANT CONNECT ON DATABASE nucleus_dev TO nucleus_dev;
GRANT CONNECT ON DATABASE nucleus_prod TO nucleus_prod;
\q
~~~

Use the generated credentials from each DATABASE_URL at the password prompts.
Then validate Caddy and start it.

~~~bash
infra run --rm --no-deps caddy caddy validate --config /etc/caddy/Caddyfile
infra up -d caddy
~~~

After changing a hostname or allowlist in shared.env, validate again and recreate
Caddy so it receives the new environment. Its named volumes preserve certificates.

## Publish and deploy

On both GitHub repositories set AWS_REGION, AWS_ECR_PUBLISH_ROLE_ARN and, if
using x86, AWS_IMAGE_PLATFORM=linux/amd64. The default is linux/arm64.
Set DEV_PUBLIC_URL and PROD_PUBLIC_URL in the frontend repo with the exact
HTTPS origins used in stack.env. GitHub Actions tests both repos and publishes
immutable ECR candidates from main or release tags. Use the digests printed
after the image scans pass. The Dev and Prod frontend builds have distinct digests.

For the manual Dev run, replace the two digest placeholders below.

~~~bash
bash deploy/release-aws.sh dev API_DIGEST DEV_WEB_DIGEST
~~~

Run the first-admin CLI in that project's API container once, using a terminal.
Repeat on Prod after its first migration. Keep passwords out of shell arguments.

~~~bash
export TARGET=dev NUCLEUS_CONFIG_DIR=/etc/nucleus CADDY_IP=172.30.10.10
docker compose --env-file /etc/nucleus/dev/stack.env \
  --env-file /etc/nucleus/dev/release.env -f deploy/compose.aws-app.yml \
  exec api python -m scripts.create_first_admin
~~~

For Prod use TARGET=prod, CADDY_IP=172.30.20.10 and the prod paths. Open the
target HTTPS /login URL from the allowed network and sign in. Test roles, leave,
policy, payslips and notifications before releasing access.

## Configure automated rollout

- Set up AWS OIDC trust for the two publisher roles. Scope each to its repository
  and trusted main or release refs, and allow push only to its intended ECR repository.
- Create GitHub environments dev and prod in the backend repo. In each set
  AWS_DEPLOY_ROLE_ARN, AWS_REGION and AWS_EC2_INSTANCE_ID. Set AWS_IMAGE_PLATFORM
  consistently with the publishers. Set deployment branch restrictions to main.
  Require an independent Prod reviewer. If the repository plan cannot enforce
  the review, keep Prod manual until the team has an enforced approval mechanism.
- Register [ssm-deploy-dev.yml](ssm-deploy-dev.yml) as NucleusDeployDev and
  [ssm-deploy-prod.yml](ssm-deploy-prod.yml) as NucleusDeployProd, as SSM Command
  documents. Use [SSM Agent 3.3.2746.0 or later](https://docs.aws.amazon.com/systems-manager/latest/userguide/parameter-troubleshooting.html) for ENV_VAR interpolation.
  Restrict each deploy role's OIDC trust to its GitHub environment, give it ECR
  read for re-scans, and scope SendCommand to its document and the EC2 instance.
  Allow reading command invocation status. The Dev role must not invoke the
  Prod document. Do not grant a generic shell document to a deploy role.
- Run Deploy Nucleus to EC2 on main. Supply the approved API and web digests.
  Verify Dev first. Prod also takes a verified recovery timestamp. The workflow
  waits for SSM to report success after database, API and frontend checks.
  Check the external HTTPS /login from a permitted network after each rollout.
  The deployment stops the selected app stack during migration. Schedule Prod
  downtime accordingly and pause external Prod writers during the cutover.

## Verify staging and approve data

Use a fresh database by default. Before writing company data, confirm the target
hostname and database, provision its Super Admin, and agree with HR which
accounts and documents can be used in Dev. Keep real payroll data in Prod unless
a staging copy is explicitly approved.

| Check | Evidence to record |
| --- | --- |
| Deployment | Record the API and web digests, schema revision, and successful readiness and HTTPS sign-in checks |
| Sign-in | Validate the matched frontend origin, Google callback and ID-token audience. Test the approved roles and a denied access case |
| HR | Confirm the approved holiday calendar and policy version. Verify policy Chat against a known answer and complete a leave approval |
| Payroll | Publish a test record through the approved publisher. Verify the PDF opens only for its intended employee |
| Scheduler | Confirm notifications. Set the HR-approved leave accrual start period before enabling accrual |
| Recovery | Restore both a database dump and employee uploads in isolation. Record the recovery timestamp and verify the alerts |

For a cutover from existing data, restore the approved source into a scratch
database, capture row counts and rehearse the exact release migrations. Migration
20261207_30 drops retired payroll data and normalises legacy Payroll Admin roles.
Keep a verified pre-upgrade backup and have the data owner review those changes
before migrating any populated target.

## Backup and recovery

Pause external database writers for the chosen environment, then run
bash deploy/backup-aws.sh prod (or dev). It pauses that stack's API and scheduler
while capturing the database and uploads. It prints an S3 recovery timestamp
after uploading the checksums. Give the operator an S3 role with access to the
environment's backup prefix and run:

~~~bash
bash deploy/restore-aws-drill.sh prod RECOVERY_TIMESTAMP
~~~

The drill verifies the checksums, restores the database and uploads in isolated
Docker storage and writes RESTORE_OK beside the backup. Prod deployment checks
for this marker. A fresh Prod DB can be backed up and drilled before its first
migration. For an operational drill with existing data, also restore a controlled
copy into an isolated application stack and verify sign-in and document access.
Do not run the demo seeds in Prod.

release.env records a successful pair, previous.env records the prior pair, and
pending.env records a deployment that has not completed verification. Diagnose
a failed migration or smoke test before clearing the pending state. Avoid blindly
redeploying older images after a schema change. If the older release is incompatible,
restore its matching backup before redeploying.

See [AWS monitoring](AWS_MONITORING.md) for logs, alerts and scheduled backups.
