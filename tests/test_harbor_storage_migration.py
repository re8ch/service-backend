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
    assert backup_env["S3_BUCKET"] == "regitry"
    assert backup_env["S3_PREFIX"] == "harbor-registry"
    assert backup_env["AWS_DEFAULT_REGION"] == "cn-hangzhou"
    assert backup["spec"]["suspend"] is False
    backup_pod = backup["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    backup_volumes = {item["name"]: item for item in backup_pod["volumes"]}
    assert backup_volumes["harbor-registry-data"]["persistentVolumeClaim"] == {
        "claimName": "harbor-registry-cephfs"
    }
    assert backup_volumes["registry-source-config"]["hostPath"] == {
        "path": "/var/lib/rancher/harbor/config/registry/config.yml",
        "type": "File",
    }
    migration = yaml.safe_load((HARBOR / "harbor-oss-to-local-migration.yaml").read_text())
    migration_script = migration["spec"]["template"]["spec"]["containers"][0]["command"][-1]
    assert 'prefix="${S3_PREFIX:-harbor-registry}"' in backup_script
    assert '"s3://${bucket}/${prefix}/registry"' in backup_script
    assert 'prefix="${S3_PREFIX:-harbor-registry}/registry"' in migration_script
    assert "head-bucket" not in backup_script
    assert "/source/config" not in backup_script
    assert "export AWS_ACCESS_KEY_ID=" in backup_script
    assert "export AWS_SECRET_ACCESS_KEY=" in backup_script
    assert "envFrom" not in backup_container


def test_registry_runtime_uses_cephfs_and_renders_filesystem_config():
    resources = [
        item
        for item in yaml.safe_load_all((HARBOR / "harbor-registry-app.yaml").read_text())
        if item
    ]
    deployments = {
        item["metadata"]["name"]: item
        for item in resources
        if item["kind"] == "Deployment"
    }
    for name in ("harbor-registry", "harbor-registryctl"):
        pod = deployments[name]["spec"]["template"]["spec"]
        assert pod["securityContext"] == {
            "fsGroup": 10000,
            "fsGroupChangePolicy": "OnRootMismatch",
        }
        volumes = {item["name"]: item for item in pod["volumes"]}
        assert volumes["harbor-data"]["persistentVolumeClaim"] == {
            "claimName": "harbor-registry-cephfs"
        }
        container = pod["containers"][0]
        mounts = {item["name"]: item for item in container["volumeMounts"]}
        assert mounts["harbor-data"] == {"name": "harbor-data", "mountPath": "/storage"}
        assert mounts["effective-registry-config"]["mountPath"] == "/etc/registry"
        init = pod["initContainers"][0]
        script = init["command"][-1]
        assert 'print "  filesystem:"' in script
        assert 'print "    rootdirectory: /storage"' in script
        assert "! grep -q '^  oss:$'" in script


def test_migrated_repository_permissions_are_repaired_once():
    resources = [
        item
        for item in yaml.safe_load_all((HARBOR / "harbor-registry-app.yaml").read_text())
        if item
    ]
    job = next(
        item
        for item in resources
        if item["kind"] == "Job"
        and item["metadata"]["name"] == "harbor-registry-cephfs-permissions-v3"
    )
    pod = job["spec"]["template"]["spec"]
    container = pod["containers"][0]
    assert container["securityContext"]["runAsUser"] == 0
    assert container["securityContext"]["capabilities"] == {
        "drop": ["ALL"],
        "add": ["CHOWN", "FOWNER", "DAC_OVERRIDE"],
    }
    assert container["volumeMounts"] == [
        {"name": "registry-data", "mountPath": "/storage"}
    ]
    assert pod["volumes"][0]["persistentVolumeClaim"] == {
        "claimName": "harbor-registry-cephfs"
    }
    script = container["command"][-1]
    assert ".re8ch-registry-permissions-v3" in script
    assert "find \"$root\" -type d" in script
    assert "chgrp 10000" in script
    assert "chmod g+rwx,g+s" in script


def test_storage_policy_allows_only_the_registry_cephfs_claim():
    policy = (HARBOR / "harbor-r640-storage-policy.yaml").read_text()
    assert "object.metadata.name in ['harbor-registry', 'harbor-registryctl']" in policy
    assert "v.name == 'harbor-data'" in policy
    assert "v.persistentVolumeClaim.claimName == 'harbor-registry-cephfs'" in policy
