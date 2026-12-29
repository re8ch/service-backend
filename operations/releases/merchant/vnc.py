"""Opt in the single R640 Portal to the reviewed Agent 001 console."""
from copy import deepcopy
import re


def render(deployment, image):
    """Return an updated desired Deployment. Never submit or serialize live metadata."""
    if not re.fullmatch(r"ghcr.io/8iops/merchant-portal@sha256:[a-f0-9]{64}", image):
        raise ValueError("immutable Portal image required")
    result = deepcopy(deployment)
    meta, spec = result["metadata"], result["spec"]
    template = spec["template"]
    labels, pod = template["metadata"]["labels"], template["spec"]
    name = "merchant-portal"
    if (result["apiVersion"] != "apps/v1" or result["kind"] != "Deployment"
            or meta["name"] != name or meta["namespace"] != "re8ch-merchant"
            or "status" in result or "managedFields" in meta
            or spec["replicas"] != 1 or spec["strategy"]["type"] != "Recreate"
            or labels.get("app") != name or labels.get("resource_ref") != "ecd636e33a475cb508d2b81cd09446e8"
            or pod.get("serviceAccountName") != name or pod.get("automountServiceAccountToken") is not False
            or pod["nodeSelector"].get("kubernetes.io/hostname") != "r640"
            or pod.get("initContainers") or len(pod["containers"]) != 1):
        raise ValueError("expected isolated merchant Portal")
    portal = pod["containers"][0]
    if portal["name"] != "portal" or portal["securityContext"].get("runAsUser") != 65532:
        raise ValueError("expected non-root Portal")
    labels["merchant.re8ch.com/vnc-pilot"] = "agent001"
    portal["image"] = image
    flag = "MERCHANT_KUBEVIRT_PILOT"
    volume = "merchant-vnc"
    portal["env"] = [e for e in portal["env"] if e["name"] != flag] + [{"name": flag, "value": "true"}]
    portal["volumeMounts"] = [m for m in portal["volumeMounts"] if m["name"] != volume] + [
        {"name": volume, "readOnly": True, "mountPath": "/run/merchant-vnc"}]
    pod["volumes"] = [v for v in pod["volumes"] if v["name"] != volume] + [
        {"name": volume, "projected": {"defaultMode": 0o444, "sources": [
            {"serviceAccountToken": {"expirationSeconds": 600, "path": "token"}},
            {"configMap": {"name": "kube-root-ca.crt", "items": [{"key": "ca.crt", "path": "ca.crt"}]}}
        ]}}]
    return result
