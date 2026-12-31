"""Tenant resources for the destination-restricted CONNECT relay."""
import re
from .desktop import RELAY_PORTS


def render(image, *, chrome_pilot=False):
    if type(chrome_pilot) is not bool:
        raise ValueError("explicit boolean required for Chrome pilot")
    if not re.fullmatch(r"ghcr.io/8iops/merchant-relay@sha256:[0-9a-f]{64}", image):
        raise ValueError("require immutable merchant relay image")
    name = "merchant-relay"
    labels = {"app": name}
    metadata = {"name": name, "namespace": "re8ch-merchant", "labels": {"tenancy.re8ch.com/tenant": "re8ch"}}
    ports = [{"name": key, "port": port, "targetPort": port} for key, port in RELAY_PORTS.items()]
    if chrome_pilot:
        ports.append({"name": "chrome-a", "port": 18086, "targetPort": 18086})
    service = {"apiVersion": "v1", "kind": "Service", "metadata": metadata,
               "spec": {"type": "ClusterIP", "selector": labels, "ports": ports}}
    container = {"name": "relay", "image": image,
                 "securityContext": {"allowPrivilegeEscalation": False, "readOnlyRootFilesystem": True,
                                     "capabilities": {"drop": ["ALL"]}, "runAsNonRoot": True, "runAsUser": 1000},
                 "resources": {"requests": {"cpu": "50m", "memory": "64Mi"},
                               "limits": {"cpu": "1", "memory": "256Mi"}},
                 "readinessProbe": {"tcpSocket": {"port": RELAY_PORTS["meta"]}, "periodSeconds": 5}}
    if chrome_pilot:
        container["env"] = [{"name": "MERCHANT_CHROME_PILOT", "value": "agent001"}]
    pod = {"nodeSelector": {"kubernetes.io/hostname": "r640"}, "automountServiceAccountToken": False,
           "enableServiceLinks": False, "containers": [container], "dnsConfig": {"options": [{"name": "ndots", "value": "1"}]},
           "securityContext": {"seccompProfile": {"type": "RuntimeDefault"}}}
    deployment = {"apiVersion": "apps/v1", "kind": "Deployment", "metadata": metadata,
                  "spec": {"replicas": 1, "strategy": {"type": "Recreate"}, "selector": {"matchLabels": labels},
                           "template": {"metadata": {"labels": labels}, "spec": pod}}}
    return service, deployment
