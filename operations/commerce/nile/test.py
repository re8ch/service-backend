"""Check the rendered staging boundary without reading any private keys."""
from pathlib import Path
import re
from preflight import render

import yaml

root = Path(__file__).resolve().parent
docs = render()
assert len(docs) == 12
images = set()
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
    images.add(container["image"])
    assert "envFrom" not in container
    env = {item["name"]: item for item in container["env"]}
    assert len(env) == len(container["env"])
    assert env["PGUSER"]["value"] == name.replace("-", "_") + "_login"
    assert env["PGDATABASE"]["value"] == "commerce_nile_test"
    assert env["PGHOST"]["value"] == "nile-postgres.payments.svc.cluster.local"
    assert env["PGSSLMODE"]["value"] == "verify-full"
    assert env["PGPORT"]["value"] == "5432"
    keys = {"PGPASSWORD"}
    if name == "nile-api":
        keys.update({"NILE_PAYER_UUID", "NILE_REQUESTER_UUID", "NILE_REVIEWER_UUID"})
    assert {key for key, item in env.items() if "valueFrom" in item} == keys
    for key in keys:
        assert env[key]["valueFrom"] == {"secretKeyRef": {"name": name + "-db", "key": key}}
    switches = {"nile-api": ["NILE_ORDERS", "NILE_PAYOUTS"],
                "nile-signer": ["NILE_SIGNING", "NILE_PAYOUTS"], "nile-worker": ["NILE_PAYOUTS"]}
    assert all(env[key]["value"] == "false" for key in switches[name])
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
assert len(images) == 1
assert re.fullmatch(r"ghcr\.io/re8ch/nile@sha256:[0-9a-f]{64}", images.pop())
postgres = {d["kind"]: d["spec"] for d in docs if d["metadata"]["name"] == "nile-postgres"}
service = postgres["Service"]
policy = postgres["CiliumNetworkPolicy"]
assert service["type"] == "ClusterIP" and service["ports"][0]["port"] == 5432
assert service["selector"] == policy["endpointSelector"]["matchLabels"] == {"app": "nile-postgres", "role": "primary"}
(rule,) = policy["ingress"]
(source,) = rule["fromEndpoints"]
assert source["matchLabels"] == {"k8s:io.kubernetes.pod.namespace": "payments"}
assert source["matchExpressions"] == [{"key": "io.cilium.k8s.policy.serviceaccount", "operator": "In",
                                       "values": ["nile-api", "nile-signer", "nile-worker"]}]
assert rule["toPorts"] == [{"ports": [{"port": "5432", "protocol": "TCP"}]}]
for role in ("payout", "supplier", "collection"):
    path = root.parents[2] / "clusters/re8ch/secrets" / f"nile-test-{role}.sops.yaml"
    data = yaml.safe_load(path.read_text())
    assert data["stringData"]["privateKey"].startswith("ENC[AES256_GCM,")
    assert data["sops"]["age"]
print("PASS: detached Nile resources, disabled workloads, isolated wallet mounts")
