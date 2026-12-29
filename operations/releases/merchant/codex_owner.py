"""Render only the private owner prerequisites. No workload, route or credential."""
from hashlib import sha256

from .workspaces import NS, SA, resource

SERVICE = "re8ch/merchant/codex-owner"
NAMESPACE = "re8ch-merchant-owner"
NAME = "catalog-" + sha256(SERVICE.encode()).hexdigest()[:24]
HOSTS = ("db-rw.re8ch.com", "re8ch-merchant-portal.apps.re8ch.com")


def render(*, enable_identity=False):
    """Review-only. Keep the dedicated namespace closed until its identity gate passes."""
    if type(enable_identity) is not bool:
        raise ValueError("explicit boolean required")
    account = {"apiVersion": "v1", "kind": "ServiceAccount", "automountServiceAccountToken": False,
               "metadata": {"name": NAME, "namespace": NAMESPACE,
                            "labels": {"tenancy.re8ch.com/tenant": "re8ch"}}}
    home = resource("v1", "PersistentVolumeClaim", NAME + "-home", NAMESPACE, {
        "accessModes": ["ReadWriteOncePod"], "storageClassName": "cephfs-r640", "volumeMode": "Filesystem",
        "resources": {"requests": {"storage": "2Gi"}}})
    deny = {"endpointSelector": {}, "ingressDeny": [{"fromEntities": ["all"]}]}
    rules = [deny]
    if not enable_identity:
        deny["egressDeny"] = [{"toEntities": ["all"]}]
    else:
        labels = {"k8s:app.kubernetes.io/name": NAME, SA: NAME}
        # NotIn matches missing labels. Both constraints must hold for the exception.
        for key, value in labels.items():
            rules.append({"endpointSelector": {"matchExpressions": [
                {"key": key, "operator": "NotIn", "values": [value]}]},
                "egressDeny": [{"toEntities": ["all"]}]})
        resolver = {NS: "kube-system", "k8s:app.kubernetes.io/name": "advanced-fabric-doh"}
        dns = {"toEndpoints": [{"matchLabels": resolver}], "toPorts": [{
            "ports": [{"port": "53", "protocol": protocol} for protocol in ("UDP", "TCP")],
            "rules": {"dns": [{"matchName": host} for host in HOSTS]}}]}
        tls = [{"toFQDNs": [{"matchName": host}], "toPorts": [{
            "ports": [{"port": "443", "protocol": "TCP"}], "serverNames": [host]}]} for host in HOSTS]
        rules.append({"endpointSelector": {"matchLabels": labels}, "egress": [dns, *tls]})
    policy = {"apiVersion": "cilium.io/v2", "kind": "CiliumNetworkPolicy",
              "metadata": {"name": NAME + "-isolation", "namespace": NAMESPACE,
                           "labels": {"tenancy.re8ch.com/tenant": "re8ch"}}, "specs": rules}
    return policy, account, home


def check_scope(service, capabilities):
    """Validate discovery inputs. This cannot prove readiness of the operator session."""
    if (service.get("owner_tenant_ref") != "re8ch" or service.get("service_ref") != SERVICE
            or capabilities.get("tenantRef") != "re8ch" or capabilities.get("nativeAccess") is not True
            or not isinstance(capabilities.get("readyNamespaces"), list)
            or NAMESPACE not in capabilities["readyNamespaces"]):
        raise ValueError("registered owner and ready dedicated namespace required")
