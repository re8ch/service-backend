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
    assert not {"NODE_EXTRA_CA_CERTS", "NODE_TLS_REJECT_UNAUTHORIZED"} & env.keys()
    assert env["PGSSLROOTCERT"]["value"] == "/run/nile-db-ca/ca.crt"
    volumes = {v["name"]: v["secret"] for v in pod["volumes"]}
    mounts = {m["name"]: m["mountPath"] for m in container["volumeMounts"] if m["readOnly"]}
    expected = {"db-ca": "/run/nile-db-ca"}
    assert volumes["db-ca"] == {"secretName": "nile-postgres-ca", "defaultMode": 288,
                                "items": [{"key": "ca.crt", "path": "ca.crt"}]}
    if name == "nile-api":
        expected["api-tls"] = "/run/nile-tls"
        assert volumes["api-tls"] == {"secretName": "nile-api-tls", "defaultMode": 288,
                                      "items": [{"key": k, "path": k} for k in ("tls.crt", "tls.key")]}
        assert container["readinessProbe"]["httpGet"] == {"scheme": "HTTPS", "path": "/healthz", "port": 8080}
    if name == "nile-signer":
        (preflight,) = pod["initContainers"]
        assert preflight["image"] == container["image"]
        assert preflight["args"] == ["wallet-check"]
        assert not preflight.get("envFrom") and not preflight.get("env")
        expected["wallet"] = "/run/nile"
        assert preflight["volumeMounts"] == [{"name": "wallet", "mountPath": "/run/nile", "readOnly": True}]
        assert volumes["wallet"]["secretName"] == "nile-test-payout"
    else:
        assert not pod.get("initContainers")
    assert mounts == expected and set(volumes) == set(expected)
    assert len(container["volumeMounts"]) == len(pod["volumes"]) == len(expected)
assert len(images) == 1
assert re.fullmatch(r"ghcr\.io/re8ch/nile@sha256:[0-9a-f]{64}", images.pop())
api = {d["kind"]: d["spec"] for d in docs if d["metadata"]["name"] == "nile-api" and "spec" in d}
assert api["Service"]["ports"] == [{"port": 8080, "targetPort": 8080}]
assert api["Service"]["selector"] == api["CiliumNetworkPolicy"]["endpointSelector"]["matchLabels"] == {"app": "nile-api"}
client, probe = api["CiliumNetworkPolicy"]["ingress"]
assert client["fromEndpoints"] == [{"matchLabels": {"app": "commerce-api", "k8s:io.kubernetes.pod.namespace": "payments"}}]
assert probe["fromEntities"] == ["host"]
assert client["toPorts"] == probe["toPorts"] == [{"ports": [{"port": "8080", "protocol": "TCP"}]}]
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
print("PASS: detached Nile resources, disabled workloads, scoped TLS and wallet mounts")
