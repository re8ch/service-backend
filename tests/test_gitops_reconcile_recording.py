import json
from pathlib import Path

import yaml


ROOT = Path(__file__).parents[1]
POLICY = ROOT / "operations/github-maintenance/gitops-reconcile-recording.json"


def test_recording_policy_journals_all_states_and_uses_issues_for_incidents():
    policy = json.loads(POLICY.read_text())
    assert policy["kind"] == "GitOpsReconcileRecordingPolicy"
    assert policy["journal"]["destination"] == "wiki-monthly-journal"
    assert policy["journal"]["repositoryScope"] == "source"
    assert set(policy["journal"]["states"]) == {"Healthy", "Failed", "Degraded", "Unknown"}
    assert policy["incident"]["contentType"] == "Issue"
    assert set(policy["incident"]["states"]) == {"Failed", "Degraded", "Unknown"}


def test_recording_policy_has_unique_sources():
    policy = json.loads(POLICY.read_text())
    repositories = [source["repository"] for source in policy["sources"]]
    assert len(repositories) == len(set(repositories)) == 3


def test_observation_workflow_matrix_matches_policy():
    policy = json.loads(POLICY.read_text())
    workflow = yaml.safe_load((ROOT / ".github/workflows/gitops-observation.yml").read_text())
    matrix = workflow["jobs"]["record"]["strategy"]["matrix"]["include"]
    actual = {(row["owner"] + "/" + row["repo"], row["workflow"]) for row in matrix}
    expected = {(row["repository"], row["workflow"]) for row in policy["sources"]}
    assert actual == expected


def test_receipt_selection_excludes_provider_and_unregistered_repositories():
    import subprocess
    script = (ROOT / "operations/github-maintenance/receipt_matrix.rb").read_text()
    definitions = script.split("\nnow = Time.now.to_i", 1)[0]
    policy = json.loads(POLICY.read_text())
    program = definitions + '\nputs JSON.generate(receipt_sources(JSON.parse(ARGV[0]), JSON.parse(ARGV[1])))'
    repos = {"1": "re8ch/service-backend", "2": "pillars-infra/network-gitops", "3": "unknown/repository", "4": "8iops/agent-gitops", "5": "re8ch/identity-gitops", "6": "biziops/identity-gitops"}
    result = subprocess.run(["ruby", "-e", program, json.dumps(repos), json.dumps(policy)],
                            text=True, capture_output=True, check=True)
    assert json.loads(result.stdout) == {"1": "re8ch/service-backend"}
    assert {s["repository"] for s in policy["externalStatus"]}.isdisjoint(
        s["repository"] for s in policy["sources"])
