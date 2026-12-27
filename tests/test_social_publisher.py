"""Verify the disabled declaration and optionally exercise its pinned offline CLI."""
import json
import os
from pathlib import Path
import re
import sched
import subprocess
from datetime import datetime, timedelta, timezone

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SPEC = yaml.safe_load((ROOT / "plugins/social-publisher.yaml").read_text())["spec"]
ROLES = {
    "author": {"submit", "cancel"},
    "reviewer": {"review", "approve"},
    "worker": {"run-due"},
    "reader": {"status"},
}


def test_offline_contract():
    source = SPEC["source"]
    assert source["type"] == "cli" and source["mode"] == "offline"
    assert source["repository"] == "https://github.com/re8ch/cloud-functions.git"
    assert source["package"] == "./cmd/social-publisher"
    assert re.fullmatch("[0-9a-f]{40}", source["revision"])
    assert SPEC["identityRef"] == "social-publisher"
    assert SPEC["publication"]["enabled"] is False
    assert SPEC["policy"]["resourceScopes"] == ["tenant-self"]
    assert set(SPEC["policy"]["allowedOperations"]) == {"discover"}.union(*ROLES.values())


@pytest.mark.skipif(not os.environ.get("SOCIAL_SOURCE"), reason="requires pinned cloud-functions checkout")
def test_offline_release(tmp_path):
    source = SPEC["source"]
    repo = Path(os.environ["SOCIAL_SOURCE"])
    assert subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip() == source["revision"]
    assert not subprocess.check_output(["git", "status", "--porcelain"], cwd=repo)
    binary = tmp_path / "social-publisher"
    subprocess.run(["go", "build", "-mod=readonly", "-o", binary, source["package"]],
                   cwd=repo, env={**os.environ, "GOWORK": "off", "GOPROXY": "off"}, check=True)
    policy = tmp_path / "policy.json"
    targets = {"telegram": "@example", "discord": "123", "bluesky": "did:plc:test",
               "dev": "", "hashnode": "demo", "x": ""}
    grants = dict(Tenant="demo", Roles={role: [role] for role in ROLES}, XBudgetMilliUSD=200,
                  Accounts={name: dict(Platform=name, Target=target, Version="v1")
                            for name, target in targets.items()})
    policy.write_text(json.dumps(grants))

    def invoke(actor, operation, reject=False, **fields):
        assert operation in SPEC["policy"]["allowedOperations"]
        result = subprocess.run([binary, policy, tmp_path, actor], capture_output=True, text=True,
                                input=json.dumps(dict(Operation=operation, **fields)), timeout=5)
        if reject:
            assert result.returncode == 1
            return
        assert result.returncode == 0, result.stderr
        return json.loads(result.stdout)

    for role, actions in ROLES.items():
        assert set(invoke(role, "discover")) == actions | {"discover"}
    invoke("outsider", "discover", reject=True)
    for field in SPEC["policy"]["deniedFields"]:
        invoke("reader", "discover", reject=True, **{field: "injected"})
    invoke("author", "run-due", reject=True)

    def now():
        return datetime.now(timezone.utc)

    def schedule(name, key, due):
        draft = invoke("author", "submit", ID=key, Account=name, Due=due.isoformat(),
                       Post=dict(Platform=name, Title="Offline test", Text="Unpublished"))
        reviewed = invoke("reviewer", "review", ID=key)
        assert reviewed == draft
        invoke("author", "approve", reject=True, ID=key, Revision=draft["Revision"])
        invoke("reviewer", "approve", reject=True, ID=key, Revision="stale")
        invoke("reviewer", "approve", ID=key, Revision=reviewed["Revision"])


    for name in targets:
        schedule(name, name, now())
    results = invoke("worker", "run-due")
    assert {j["ID"] for j in results} == set(targets)
    assert all(j["State"] == "simulated" and j["Receipt"].startswith("offline:") for j in results)

    due = now() + timedelta(seconds=2)
    schedule("dev", "rotated", due)
    schedule("telegram", "later", due)
    assert invoke("worker", "run-due") == []
    grants["Accounts"]["dev"]["Version"] = "v2"
    policy.write_text(json.dumps(grants))
    scheduler = sched.scheduler()
    results = []
    scheduler.enter(max(0, (due - now()).total_seconds()), 1,
                    lambda: results.extend(invoke("worker", "run-due")))
    scheduler.run()
    assert {j["ID"]: j["State"] for j in results} == {"rotated": "revoked", "later": "simulated"}
    assert invoke("worker", "run-due") == []
