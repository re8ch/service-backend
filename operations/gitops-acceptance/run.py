#!/usr/bin/env python3
"""Black-box GitOps user journey. Imports no production CLI implementation."""

import json
import os
import subprocess
import urllib.request
from pathlib import Path


ROOT = Path(__file__).resolve().parent
SCENARIO = json.loads((ROOT / "scenarios/user-journey.json").read_text())
SECRET_SENTINEL = "must-not-appear-in-output"


def invoke(binary, *args, success=True):
    env = dict(os.environ, KUBECONFIG="/does/not/exist", GITOPS_ACCEPTANCE_SECRET=SECRET_SENTINEL)
    result = subprocess.run([binary, *args], text=True, capture_output=True, env=env, timeout=10)
    combined = result.stdout + result.stderr
    assert SECRET_SENTINEL not in combined, "command exposed secret material"
    if success:
        assert result.returncode == 0, combined
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError as error:
            raise AssertionError("successful command did not emit one JSON object") from error
    assert result.returncode != 0, "unsafe command unexpectedly succeeded"
    try:
        failure = json.loads(result.stderr)
    except json.JSONDecodeError as error:
        raise AssertionError("failed command did not emit structured guidance") from error
    assert failure.get("error")
    assert failure.get("guidance")
    return failure


def mutations():
    with urllib.request.urlopen(os.environ["GITOPS_CLOUD_URL"] + "/debug/state", timeout=5) as response:
        return json.load(response)["deliveryMutations"]


def require_fields(value, names):
    missing = set(names) - set(value)
    assert not missing, f"missing required fields: {sorted(missing)}"


def wait_healthy(binary, operation):
    phases = []
    for _ in SCENARIO["statusPhases"]:
        value = invoke(binary, "status", operation["operationId"], "--output", "json")
        phases.append(value["phase"])
    assert phases == SCENARIO["statusPhases"]
    receipt = value.get("receipt")
    require_fields(receipt or {}, SCENARIO["receiptRequired"])
    assert receipt["source"] == "cluster"
    assert receipt["clusterRef"] == operation["target"].split("/", 1)[0]
    assert receipt["operationId"] == operation["operationId"]
    assert receipt["observedDigest"] == operation["requestedDigest"]
    assert receipt["health"] == "healthy"
    require_fields(value.get("functional") or {}, SCENARIO["functionalRequired"])
    assert value["functional"]["status"] == "passed"
    assert value["elapsedMilliseconds"] >= 0
    return value


def journey(binary):
    v1 = str(ROOT / "fixtures/release-v1.json")
    v2 = str(ROOT / "fixtures/release-v2.json")
    flux = str(ROOT / "fixtures/flux-compatible.json")
    target = SCENARIO["target"]

    before = mutations()
    plan1 = invoke(binary, "plan", "--file", v1, "--target", target, "--output", "json")
    same_plan = invoke(binary, "plan", "--file", v1, "--target", target, "--output", "json")
    require_fields(plan1, SCENARIO["planRequired"])
    assert plan1 == same_plan, "identical planning input was not deterministic"
    assert mutations() == before, "plan performed a delivery mutation"

    wrong_target = invoke(binary, "plan", "--file", v1, "--target", "wrong/demo", "--output", "json", success=False)
    assert "target" in wrong_target["error"]
    unknown_plan = invoke(binary, "apply", "--plan", "plan_unknown", "--output", "json", success=False)
    assert "plan" in unknown_plan["error"]
    assert mutations() == before, "rejected input performed a delivery mutation"

    flux_plan = invoke(binary, "plan", "--file", flux, "--target", target, "--output", "json")
    assert flux_plan["releaseId"] == "demo-flux"
    assert flux_plan["changes"][0]["object"].startswith("kustomize.toolkit.fluxcd.io/Kustomization/")
    assert mutations() == before, "Flux-compatible planning performed a delivery mutation"

    operation1 = invoke(binary, "apply", "--plan", plan1["planId"], "--output", "json")
    duplicate = invoke(binary, "apply", "--plan", plan1["planId"], "--output", "json")
    require_fields(operation1, SCENARIO["operationRequired"])
    assert duplicate == operation1, "duplicate apply was not idempotent"
    assert mutations() == before + 1
    wait_healthy(binary, operation1)

    missing_approval = invoke(
        binary, "rollback", SCENARIO["releaseId"], "--to", plan1["bundleDigest"], "--output", "json", success=False
    )
    assert "approval" in missing_approval["error"]
    assert mutations() == before + 1, "unapproved rollback performed a delivery mutation"

    plan2 = invoke(binary, "plan", "--file", v2, "--target", target, "--output", "json")
    operation2 = invoke(binary, "apply", "--plan", plan2["planId"], "--output", "json")
    wait_healthy(binary, operation2)

    rollback = invoke(binary, "rollback", SCENARIO["releaseId"], "--to", plan1["bundleDigest"],
                      "--approval", "issue://3606/acceptance", "--output", "json")
    assert rollback["requestedDigest"] == plan1["bundleDigest"]
    assert rollback.get("action") == "rollback"
    final = wait_healthy(binary, rollback)
    assert final["receipt"]["observedDigest"] == plan1["bundleDigest"]
    assert mutations() == before + 3


def main():
    binary = os.environ.get("GITOPS_BIN", str(ROOT / "reference/gitops.py"))
    if not Path(binary).is_file() or not os.access(binary, os.X_OK):
        raise SystemExit(f"GITOPS_BIN is not an executable file: {binary}")
    journey(binary)
    print("gitops acceptance: plan/apply/status/rollback contract passed")


if __name__ == "__main__":
    main()
