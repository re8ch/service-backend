"""Check the rendered staging boundary without reading any private keys."""
from pathlib import Path
import subprocess

import yaml

root = Path(__file__).resolve().parent
render = subprocess.check_output(["kustomize", "build", str(root)])
docs = list(yaml.safe_load_all(render))
assert len(docs) == 10
for doc in docs:
    assert doc["metadata"]["namespace"] == "payments"
    kind = doc["kind"]
    if kind == "Deployment":
        assert doc["spec"]["replicas"] == 0
        pod = doc["spec"]["template"]["spec"]
    elif kind == "CronJob":
        assert doc["spec"]["suspend"] is True
        assert doc["spec"]["concurrencyPolicy"] == "Forbid"
        pod = doc["spec"]["jobTemplate"]["spec"]["template"]["spec"]
    else:
        assert kind in ("ServiceAccount", "Service", "CiliumNetworkPolicy")
        continue
    name = doc["metadata"]["name"]
    assert pod["serviceAccountName"] == name
    assert not pod["automountServiceAccountToken"]
    assert len(pod["containers"]) == 1
    container = pod["containers"][0]
    assert all(item["value"] == "false" for item in container["env"])
    assert container["envFrom"] == [{"secretRef": {"name": name + "-db"}}]
    if name == "nile-signer":
        (preflight,) = pod["initContainers"]
        assert preflight["image"] == container["image"]
        assert preflight["args"] == ["wallet-check"]
        assert not preflight.get("envFrom") and not preflight.get("env")
        assert preflight["volumeMounts"] == container["volumeMounts"]
        assert preflight["volumeMounts"][0]["readOnly"]
        assert pod["volumes"][0]["secret"]["secretName"] == "nile-test-payout"
    else:
        assert not pod.get("volumes") and not pod.get("initContainers")
for role in ("payout", "supplier", "collection"):
    path = root.parents[2] / "clusters/re8ch/secrets" / f"nile-test-{role}.sops.yaml"
    data = yaml.safe_load(path.read_text())
    assert data["stringData"]["privateKey"].startswith("ENC[AES256_GCM,")
    assert data["sops"]["age"]
print("PASS: detached Nile resources, disabled workloads, isolated wallet mounts")
