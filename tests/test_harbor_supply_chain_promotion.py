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
    assert spec["signer"].endswith("@refs/tags/v0.1.3")
    assert spec["issuer"] == "https://token.actions.githubusercontent.com"


def test_temporary_worker_release_uses_the_reviewed_source_digest():
    source = yaml.safe_load((ROOT / "operations/releases/harbor-supply-chain-worker-image.yaml").read_text())["spec"]
    documents = list(yaml.safe_load_all(SUPPLY_CHAIN.read_text()))
    deployment = next(document for document in documents if document.get("kind") == "Deployment")
    worker = next(container for container in deployment["spec"]["template"]["spec"]["containers"] if container["name"] == "worker")

    assert worker["image"] == source["source"]
    assert worker["image"].startswith("ghcr.io/re8ch/harbor-supply-chain-worker@sha256:")
    assert deployment["metadata"]["annotations"] == {
        "delivery.re8ch.com/image-source": "operations/releases/harbor-supply-chain-worker-image.yaml",
        "delivery.re8ch.com/temporary-registry-exception": "issue-4226",
        "delivery.re8ch.com/removal-condition": "issue-4213-ready",
    }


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
