#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 3 || ! "$2" =~ ^i-[0-9a-f]+$ ]]; then
    echo "Usage: $0 AWS_REGION EC2_INSTANCE_ID OPERATIONS_SNS_TOPIC_ARN" >&2
    exit 1
fi
region="$1"
instance="$2"
topic="$3"
if [[ ! "$topic" == "arn:aws:sns:$region:"*:* ]]; then
    echo "Supply an operations SNS topic in the EC2 region." >&2
    exit 1
fi

alarm() {
    aws cloudwatch put-metric-alarm --region "$region" \
        --alarm-actions "$topic" --treat-missing-data breaching "$@"
}
alarm --alarm-name "nucleus-$instance-disk" \
    --namespace Nucleus/Host --metric-name disk_used_percent \
    --dimensions "Name=InstanceId,Value=$instance" --statistic Maximum \
    --period 60 --evaluation-periods 3 --threshold 80 \
    --comparison-operator GreaterThanThreshold
alarm --alarm-name "nucleus-$instance-availability" \
    --namespace AWS/EC2 --metric-name StatusCheckFailed \
    --dimensions "Name=InstanceId,Value=$instance" --statistic Maximum \
    --period 60 --evaluation-periods 2 --threshold 1 \
    --comparison-operator GreaterThanOrEqualToThreshold
for target in dev prod; do
    alarm --alarm-name "nucleus-$instance-$target-backup" \
        --namespace Nucleus/Backup --metric-name Success \
        --dimensions "Name=Environment,Value=$target" --statistic Minimum \
        --period 86400 --evaluation-periods 1 --threshold 1 \
        --comparison-operator LessThanThreshold
done
