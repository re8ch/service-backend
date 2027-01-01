from pathlib import Path
import yaml

BASE = Path(__file__).parents[1] / "operations/api-conformance"


def test_pull_projection_cannot_target_app_key_namespace():
    contract = yaml.safe_load((BASE / "runner-projection/policy.yaml").read_text())
    assert contract["kind"] == "ConfigMap"
    assert contract["metadata"]["namespace"] == "api-conformance-runners"
    assert contract["data"]["authority"] == "flux-system-policy-boundary"
    assert "re8ch-app-secrets" not in (BASE / "runner-projection/policy.yaml").read_text()



def test_executor_cutover_keeps_runner_bootstrap_separate():
    root = yaml.safe_load((BASE / "kustomization.yaml").read_text())
    assert not any(resource.startswith("runner-") for resource in root["resources"])
    assert (BASE / "runner-bootstrap/resources.yaml").is_file()
