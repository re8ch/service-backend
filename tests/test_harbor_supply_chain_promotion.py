import os
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "operations/releases/prepare_supply_chain_authority.py"
SUPPLY_CHAIN = ROOT / "platform/birfucate-metering/supply-chain.yaml"


def test_source_lock_is_immutable_and_reviewed():
    document = yaml.safe_load((ROOT / "operations/releases/harbor-supply-chain-worker-image.yaml").read_text())
    spec = document["spec"]
    assert spec["source"].startswith("ghcr.io/re8ch/harbor-supply-chain-worker@sha256:")
    assert len(spec["sourceRevision"]) == 40
    assert spec["signer"].endswith("@refs/tags/v0.1.5")
    assert spec["issuer"] == "https://token.actions.githubusercontent.com"


def test_promotion_cannot_write_or_deploy_observability_authority():
    path = ROOT / ".github/workflows/harbor-supply-chain-promote.yml"
    workflow = yaml.safe_load(path.read_text())
    job = workflow["jobs"]["promote"]
    assert "self-hosted" in job["runs-on"]
    setup = next(step for step in job["steps"] if "docker/setup-buildx-action@" in step.get("uses", ""))
    assert setup["with"]["driver"] == "docker"
    assert job["env"]["DOCKER_API_VERSION"] == ""
    assert job["env"]["BUILDX_BUILDER"] == "default"
    assert job["env"]["DOCKER_CONTEXT"] == "default"
    assert job["permissions"] == {"contents": "read", "id-token": "write", "packages": "read"}
    steps = job["steps"]
    assert not any("create-github-app-token" in step.get("uses", "") for step in steps)
    assert not any("create-pull-request" in step.get("uses", "") for step in steps)
    commands = "\n".join(step.get("run", "") for step in steps)
    assert "gh pr merge" not in commands
    assert "gh workflow run" not in commands
    assert "r640-mihomos" not in commands
    assert "source-index.json" in commands
    assert "target-index.json" in commands
    assert '--certificate-github-workflow-sha "$SOURCE_REVISION"' in commands


@pytest.mark.parametrize("runner_temp", ["", "/"])
def test_registry_cleanup_rejects_invalid_temp_directory(runner_temp, tmp_path):
    workflow = yaml.safe_load((ROOT / ".github/workflows/harbor-supply-chain-promote.yml").read_text())
    cleanup = next(step for step in workflow["jobs"]["promote"]["steps"]
                   if step.get("name") == "Remove isolated registry authentication")
    fake_rm = tmp_path / "rm"
    fake_rm.write_text("#!/bin/sh\nprintf 'unexpected deletion'\n")
    fake_rm.chmod(0o700)
    result = subprocess.run(["bash", "-e", "-c", cleanup["run"]], text=True, capture_output=True,
                            env={**os.environ, "RUNNER_TEMP": runner_temp,
                                 "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]})
    assert result.returncode != 0
    assert "unexpected deletion" not in result.stdout


def test_worker_release_uses_last_known_ready_harbor_digest():
    documents = list(yaml.safe_load_all(SUPPLY_CHAIN.read_text()))
    deployment = next(document for document in documents if document.get("kind") == "Deployment")
    worker = next(container for container in deployment["spec"]["template"]["spec"]["containers"] if container["name"] == "worker")

    assert worker["image"] == (
        "registry.re8ch.com/image/re8ch-harbor-supply-chain@"
        "sha256:73c704456496e5f94a087223544f31b28530d0b7992aabc38081455e96d9ed48"
    )
    assert "annotations" not in deployment["metadata"]


def test_prepare_rejects_unreviewed_image():
    result = subprocess.run([
        "python", str(SCRIPT), "--authority-root", "/tmp/unused",
        "--image", "registry.re8ch.com/image/other@sha256:" + "a" * 64,
        "--release-run", "https://github.com/re8ch/service-backend/actions/runs/1",
        "--source-revision", "b" * 40,
    ], text=True, capture_output=True)
    assert result.returncode != 0
    assert "immutable supply-chain Harbor reference" in result.stderr


def test_prepare_requires_one_exact_declaration():
    image = "registry.re8ch.com/image/re8ch-harbor-supply-chain@sha256:" + "a" * 64
    with tempfile.TemporaryDirectory() as directory:
        root = Path(directory)
        (root / "clusters/re8ch").mkdir(parents=True)
        (root / "clusters/re8ch/resources.yaml").write_text("kind: ConfigMap\n")
        result = subprocess.run([
            "python", str(SCRIPT), "--authority-root", str(root), "--image", image,
            "--release-run", "https://github.com/re8ch/service-backend/actions/runs/1",
            "--source-revision", "b" * 40,
        ], text=True, capture_output=True)
    assert result.returncode != 0
    assert "expected exactly one supply-chain image" in result.stderr
