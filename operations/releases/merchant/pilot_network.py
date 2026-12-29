"""Offline desired-state transformation. No delivery or network clients."""
from copy import deepcopy

DESKTOP = "re8ch-desktop"
MERCHANT = "re8ch-merchant"
VM = "catalog-662f6c7993fb8e3fe5802b98"
NS = "k8s:io.kubernetes.pod.namespace"
RELAY = f"merchant-relay.{MERCHANT}.svc.cluster.local"


def _policy(namespace, name, **rules):
    return {"apiVersion": "cilium.io/v2", "kind": "CiliumNetworkPolicy",
            "metadata": {"namespace": namespace, "name": name}, **rules}


def _offline():
    return _policy(DESKTOP, "catalog-desktop-isolation", spec={
        "endpointSelector": {}, "ingressDeny": [{"fromEntities": ["all"]}],
        "egressDeny": [{"toEntities": ["all"]}]})


def _online():
    pilot = {"k8s:catalog.re8ch.com/desktop": VM, "k8s:kubevirt.io": "virt-launcher"}
    relay = {"k8s:app": "merchant-relay"}
    dns = {NS: "kube-system", "k8s:app.kubernetes.io/name": "advanced-fabric-doh"}

    def connect():
        return [{"ports": [{"port": "18086", "protocol": "TCP"}]}]

    receive = _policy(MERCHANT, "merchant-relay-chrome-agent001", spec={
        "endpointSelector": {"matchLabels": relay},
        "ingress": [{"fromEndpoints": [{"matchLabels": {NS: DESKTOP, **pilot}}],
                     "toPorts": connect()}]})
    # NotIn includes missing labels. Separate rules implement OR across mismatches.
    rules = [{"endpointSelector": {}, "ingressDeny": [{"fromEntities": ["all"]}]}]
    for key, value in pilot.items():
        rules.append({"endpointSelector": {"matchExpressions": [
            {"key": key, "operator": "NotIn", "values": [value]}]},
            "egressDeny": [{"toEntities": ["all"]}]})
    rules.append({"endpointSelector": {"matchLabels": pilot}, "egress": [
        {"toEndpoints": [{"matchLabels": dns}], "toPorts": [{
            "ports": [{"port": "53", "protocol": p} for p in ("UDP", "TCP")],
            "rules": {"dns": [{"matchName": RELAY}]}}]},
        {"toEndpoints": [{"matchLabels": {NS: MERCHANT, **relay}}], "toPorts": connect()}]})
    return receive, _policy(DESKTOP, "catalog-desktop-isolation", specs=rules)


def render(isolation, *, enable=False):
    """Accept only the exact offline seed. Return relay first and isolation last."""
    if isolation != _offline() or type(enable) is not bool:
        raise ValueError("expected reviewed offline isolation and explicit boolean")
    if not enable:
        return (deepcopy(isolation),)
    return _online()


def rollback(isolation):
    """Restore isolation before retiring the dedicated relay ingress policy."""
    if isolation != _online()[1]:
        raise ValueError("unexpected pilot isolation")
    return _offline()
