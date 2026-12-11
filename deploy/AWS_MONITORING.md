# AWS monitoring and backup scheduling

## Logs and host metrics

Create CloudWatch Logs groups /nucleus/shared, /nucleus/dev and /nucleus/prod
in the same region as EC2. Configure retention and grant the EC2 role
logs:CreateLogStream and logs:PutLogEvents scoped to those groups. Add the
CloudWatch Logs overlay for the shared stack:

~~~bash
export AWS_REGION=ap-south-1
docker compose --env-file /etc/nucleus/shared.env \
  -f deploy/compose.aws-shared.yml -f deploy/compose.aws-shared-logs.yml up -d
~~~

Set NUCLEUS_CLOUDWATCH_LOGS=true in /etc/nucleus/aws.env. Subsequent Dev and
Prod releases use the app logging overlay and backup runs publish a success or
failure metric. Grant cloudwatch:PutMetricData for Nucleus/Host and
Nucleus/Backup. Install the CloudWatch agent on EC2 and start it with
deploy/cloudwatch-agent.json. This measures the root disk. If Docker is on a
separate EBS mount, adjust the resources setting to monitor that filesystem.

Create and confirm an operations SNS subscription before using its ARN.
Create the alarms with bash deploy/configure-aws-alarms.sh REGION INSTANCE_ID
SNS_TOPIC_ARN using an operator role that can configure CloudWatch alarms.

| Alarm | Metric and dimensions | Suggested trigger |
| --- | --- | --- |
| Host disk | Nucleus/Host disk_used_percent, InstanceId | Above 80% for 3 consecutive one-minute periods |
| Host availability | AWS/EC2 StatusCheckFailed, InstanceId | At least 1 for 2 consecutive one-minute periods |
| Dev backup | Nucleus/Backup Success, Environment=dev | Daily minimum below 1, or missing data |
| Prod backup | Nucleus/Backup Success, Environment=prod | Daily minimum below 1, or missing data |

For an external Prod probe, create an HTTPS endpoint health check in Route 53
against the Prod hostname and /login once the site is public. Configure an alarm
and send it to operations. If access is restricted, probe from a separately
managed external runner on the approved network instead.

## Schedule and verify backups

Install the service and timer templates in /etc/systemd/system. Schedule Dev and
Prod at different times to avoid contention on the shared release lock. The
template defaults to 02:00 UTC. Set an override for one timer with an empty
OnCalendar line followed by the approved alternate time. Schedule only during a
window when external payroll and any other writers can be paused.

~~~bash
sudo install -m 644 deploy/nucleus-backup@.service deploy/nucleus-backup@.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now nucleus-backup@dev.timer nucleus-backup@prod.timer
systemctl list-timers 'nucleus-backup@*'
~~~

Confirm a backup is visible in S3 and the Success metric reached CloudWatch.
Run the restore drill from the AWS runbook. Test the SNS alert path and record
who owns first response. Schedule encrypted EBS snapshots separately from
application backups.
