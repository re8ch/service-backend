import os
import copy
import importlib.util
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
    assert spec["signer"].endswith("@refs/tags/v0.1.10")
    assert spec["issuer"] == "https://token.actions.githubusercontent.com"


def test_promotion_cannot_write_or_deploy_observability_authority():
    path = ROOT / ".github/workflows/harbor-supply-chain-promote.yml"
    workflow = yaml.safe_load(path.read_text())
    job = workflow["jobs"]["promote"]
    assert job["runs-on"] == "ubuntu-24.04"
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
    assert job["timeout-minutes"] == 140
    assert "for budget in 120m 8m 5m" in commands
    assert 'timeout --signal=TERM --kill-after=30s "$budget" "$@"' in commands
    assert commands.index("sha256sum -c -") < commands.index("docker login")
    assert "registry set registry.re8ch.com --blob-max 1048576 --blob-chunk 1048576" in commands
    assert 'retry "$RUNNER_TEMP/regctl" image copy "$SOURCE" "$staging"' in commands
    assert "source-index.json" in commands
    assert "target-index.json" in commands
    assert '--certificate-github-workflow-sha "$SOURCE_REVISION"' in commands


def test_cloud_worker_copy_exception_cannot_expand_authority():
    path = Path(".github/workflows/harbor-supply-chain-promote.yml")
    document = yaml.safe_load((ROOT / path).read_text())
    spec = importlib.util.spec_from_file_location("worker_copy_policy", ROOT / "tests/check_no_github_hosted_runners.py")
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    assert policy.isolated_worker_copy(path, "promote", document, document["jobs"]["promote"])
    for case in ("runner", "environment", "branch", "contents", "actions", "trigger", "default", "extra_input", "component", "component_default", "path", "job"):
        candidate = copy.deepcopy(document)
        job = candidate["jobs"]["promote"]
        target, name = path, "promote"
        if case == "runner": job["runs-on"] = "ubuntu-latest"
        if case == "environment": job["environment"] = "other"
        if case == "branch": job["if"] = "true"
        if case == "contents": job["permissions"]["contents"] = "write"
        if case == "actions": job["permissions"]["actions"] = "write"
        trigger = candidate.get("on", candidate.get(True))
        if case == "trigger": trigger["push"] = {}
        if case == "default": trigger["workflow_dispatch"]["inputs"]["execute"]["default"] = True
        if case == "extra_input": trigger["workflow_dispatch"]["inputs"]["target"] = {"type": "string"}
        if case == "component": trigger["workflow_dispatch"]["inputs"]["component"]["options"].append("arbitrary")
        if case == "component_default": trigger["workflow_dispatch"]["inputs"]["component"]["default"] = "source-broker"
        if case == "path": target = Path(".github/workflows/other.yml")
        if case == "job": name = "deploy"
        assert not policy.isolated_worker_copy(target, name, candidate, job), case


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


def test_worker_copy_uses_only_the_reviewed_image_project_publisher():
    path = ROOT / ".github/workflows/harbor-supply-chain-promote.yml"
    document = yaml.safe_load(path.read_text())
    steps = document["jobs"]["promote"]["steps"]
    auth = next(step for step in steps if step.get("name") == "Authenticate isolated registries")
    assert auth["env"]["HARBOR_USERNAME"] == "${{ secrets.TENANT_MCP_REGISTRY_USERNAME }}"
    assert auth["env"]["HARBOR_PASSWORD"] == "${{ secrets.TENANT_MCP_REGISTRY_PASSWORD }}"
    assert "[[ \"$HARBOR_USERNAME\" != robot\\$image+github-tenant-mcp ]]" in auth["run"]
    assert "secrets.HARBOR_USERNAME" not in path.read_text()
    assert "secrets.HARBOR_PASSWORD" not in path.read_text()
    copy_step = next(step for step in steps if step.get("name") == "Verify, copy, sign and prove immutable identity")
    assert copy_step["env"]["TARGET_REPOSITORY"] == "${{ steps.lock.outputs.target }}"


def test_component_locks_cannot_cross_signer_or_target(tmp_path):
    spec = importlib.util.spec_from_file_location("supply_chain_component", ROOT / "operations/releases/supply_chain_component.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original = yaml.safe_load((ROOT / "operations/releases/harbor-supply-chain-worker-image.yaml").read_text())
    directory = tmp_path / "operations/releases"
    directory.mkdir(parents=True)
    (directory / "harbor-supply-chain-worker-image.yaml").write_text(yaml.safe_dump(original))
    worker = module.reviewed_component(tmp_path, "worker")
    assert worker["source"] == original["spec"]["source"]
    assert worker["target"] == "registry.re8ch.com/image/re8ch-harbor-supply-chain"
    broker = copy.deepcopy(original)
    broker["metadata"]["name"] = "runtime-source-broker"
    broker["spec"]["signer"] = module.SOURCE_REPOSITORY + "/.github/workflows/source-broker-release.yaml@refs/heads/main"
    path = directory / "runtime-source-broker-image.yaml"
    path.write_text(yaml.safe_dump(broker))
    assert module.reviewed_component(tmp_path, "source-broker")["target"] == "registry.re8ch.com/image/re8ch-runtime-source-broker"
    for field, value in [("signer", original["spec"]["signer"]), ("source", "ghcr.io/other@sha256:" + "a" * 64),
                         ("sourceRevision", "main"), ("issuer", "https://unreviewed.example"), ("releaseRun", "")]:
        changed = copy.deepcopy(broker)
        changed["spec"][field] = value
        path.write_text(yaml.safe_dump(changed))
        with pytest.raises(ValueError):
            module.reviewed_component(tmp_path, "source-broker")
    with pytest.raises(ValueError):
        module.reviewed_component(tmp_path, "../../worker")


@pytest.mark.parametrize("publisher,allowed", [("robot$image+github-tenant-mcp", True), ("admin", False)])
def test_publisher_identity_binding_rejects_fallback_before_login(tmp_path, publisher, allowed):
    document = yaml.safe_load((ROOT / ".github/workflows/harbor-supply-chain-promote.yml").read_text())
    auth = next(step for step in document["jobs"]["promote"]["steps"]
                if step.get("name") == "Authenticate isolated registries")
    fake_docker = tmp_path / "docker"
    fake_docker.write_text("#!/bin/sh\nprintf 'login-called\\n' >> \"$AUTH_TEST_CALLS\"\ncat >/dev/null\n")
    fake_docker.chmod(0o700)
    calls = tmp_path / "calls"
    result = subprocess.run(["bash", "-e", "-c", auth["run"]], text=True, capture_output=True,
                            env={**os.environ, "RUNNER_TEMP": str(tmp_path), "GITHUB_ENV": str(tmp_path / "env"),
                                 "HARBOR_USERNAME": publisher, "HARBOR_PASSWORD": "fixture-password",
                                 "GHCR_USERNAME": "fixture-user", "GHCR_TOKEN": "fixture-token",
                                 "AUTH_TEST_CALLS": str(calls), "PATH": str(tmp_path) + os.pathsep + os.environ["PATH"]})
    assert (result.returncode == 0) is allowed
    assert calls.exists() is allowed
    if allowed:
        assert calls.read_text().splitlines() == ["login-called", "login-called"]
    assert "fixture-password" not in result.stdout + result.stderr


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
