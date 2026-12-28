"""One bounded read from an ARC job. IAM enforces access independently of the plan."""
import hashlib
import os
import sys
from pathlib import Path

import boto3
from botocore.exceptions import ClientError

sys.path.insert(0, str(Path("strata/operations/interfaces").resolve()))
from resources import match_attachments


def require(value, stage):
    if not value:
        raise SystemExit(f"failed: {stage}")


def main():
    role = os.environ["ROLE"]
    owner = role.split(":")[4]
    name = role.split("/")[-1]
    identity = boto3.client("sts").get_caller_identity()
    session = "consumer-" + os.environ["GITHUB_RUN_ID"]
    require(identity["Arn"] == f"arn:aws:sts::{owner}:assumed-role/{name}/{session}", "identity")
    print("PASS temporary workload role")
    bucket = os.environ["BUCKET"]
    key = "pilot/fixture"
    scope = dict(tenant="re8ch", principal=name, provider="aws", providerAccount=owner,
                 epoch=1, resource=f"arn:aws:s3:::{bucket}/{key}")
    service = dict(serviceRef="re8ch/s3-consumer", requires=[dict(name="fixture", protocol="s3")],
                   attachments=dict(fixture=dict(scope, operation="s3:GetObject")))
    # This fixture checks adapter compatibility. It is not a live tenant grant.
    snapshot = dict(serviceRef=service["serviceRef"], grants=dict(
        fixture=dict(scope, active=True, operations=["s3:GetObject"])))
    match = match_attachments(service, snapshot)["matches"][0]
    print("PASS Strata scope comparison")
    s3 = boto3.client("s3")
    args = dict(Bucket=bucket, ExpectedBucketOwner=match["providerAccount"])
    obj = s3.get_object(**args, Key=key)
    with obj["Body"] as stream:
        data = stream.read(1025)
    require(0 < len(data) <= 1024 and hashlib.sha256(data).hexdigest() == os.environ["EXPECTED_SHA256"],
            "content")
    print("PASS HTTPS GetObject and SHA-256")
    for label, probe in [
        ("list", lambda: s3.list_objects_v2(**args, MaxKeys=1)),
        ("other key", lambda: s3.get_object(**args, Key="pilot/out-of-scope")),
        ("wrong owner", lambda: s3.get_object(Bucket=bucket, Key=key, ExpectedBucketOwner="000000000000")),
    ]:
        try:
            probe()
        except ClientError as exc:
            require(exc.response["ResponseMetadata"]["HTTPStatusCode"] == 403, label)
            print(f"PASS denied {label} (403)")
        else:
            raise SystemExit(f"unexpected access: {label}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        raise SystemExit(f"consumer error: {type(exc).__name__}") from None
