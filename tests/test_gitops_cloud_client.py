import json
import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "operations/gitops-intent/gitops"


def invoke(*args, env=None):
    return subprocess.run([str(CLI), *args], text=True, capture_output=True,
                          env={**os.environ, **(env or {})})


def test_apply_requires_remote_identity_without_checkout():
    result = invoke("apply", "--plan", "pln_" + "a" * 24, "--digest", "sha256:" + "b" * 64,
                    "--idempotency-key", "request-1234", env={"GITOPS_CLOUD_URL": "", "GITOPS_TOKEN": ""})
    assert result.returncode == 2
    failure = json.loads(result.stderr)
    assert "short-lived" in failure["error"]
    assert failure["guidance"]


def test_rollback_fails_closed_until_workflow_supports_history_digest():
    result = invoke("rollback", "op_" + "a" * 24, "--to", "previous-healthy")
    assert result.returncode == 2
    assert "history-bound" in json.loads(result.stderr)["error"]
