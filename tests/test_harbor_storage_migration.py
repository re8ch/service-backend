from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
HARBOR = ROOT / "clusters/re8ch/components/harbor"


def test_oss_migration_targets_the_staged_registry_claim():
    job = yaml.safe_load((HARBOR / "harbor-oss-to-local-migration.yaml").read_text())
    pod = job["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert container["envFrom"] == [{"secretRef": {"name": "harbor-s3-backend"}}]
    env = {item["name"]: item["value"] for item in container["env"]}
    assert env["S3_ENDPOINT_URL"] == "https://oss-cn-hangzhou.aliyuncs.com"
    assert env["AWS_DEFAULT_REGION"] == "cn-hangzhou"
    assert env["AWS_CLI_CONNECT_TIMEOUT"] == "10"
    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert volumes["registry-data"]["persistentVolumeClaim"] == {
        "claimName": "harbor-registry-cephfs"
    }
    assert volumes["registry-source-config"]["hostPath"] == {
        "path": "/var/lib/rancher/harbor/config/registry/config.yml",
        "type": "File",
    }
    source_mount = next(
        mount
        for mount in container["volumeMounts"]
        if mount["name"] == "registry-source-config"
    )
    assert source_mount["mountPath"] == "/source-config/config.yml"
    assert "subPath" not in source_mount
    script = container["command"][-1]
    assert "s3 sync" in script
    assert "addressing_style virtual" in script
    assert "head-bucket" not in script
    assert '"s3://${bucket}/${prefix}" /target' in script
    assert "export AWS_ACCESS_KEY_ID=" in script
    assert "export AWS_SECRET_ACCESS_KEY=" in script
    assert "remote_count" in script and "local_count" in script
    assert "remote_bytes" in script and "local_bytes" in script


def test_local_primary_and_oss_backup_share_the_same_registry_prefix():
    backup = yaml.safe_load((HARBOR / "harbor-s3-backup.yaml").read_text())
    backup_script = backup["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]["command"][-1]
    backup_container = backup["spec"]["jobTemplate"]["spec"]["template"]["spec"]["containers"][0]
    backup_env = {item["name"]: item["value"] for item in backup_container["env"]}
    assert backup_env["S3_ENDPOINT_URL"] == "https://oss-cn-hangzhou.aliyuncs.com"
    migration = yaml.safe_load((HARBOR / "harbor-oss-to-local-migration.yaml").read_text())
    migration_script = migration["spec"]["template"]["spec"]["containers"][0]["command"][-1]
    assert 'prefix="${S3_PREFIX:-harbor-registry}"' in backup_script
    assert '"s3://${bucket}/${prefix}/registry"' in backup_script
    assert 'prefix="${S3_PREFIX:-harbor-registry}/registry"' in migration_script
