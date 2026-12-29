from pathlib import Path
import unittest

import yaml

from .pilot_network import render, rollback


class PilotNetwork(unittest.TestCase):
    def setUp(self):
        seed = Path(__file__).parent.parent / "platform-root-seed/catalog-desktop-access.yaml"
        self.offline = next(yaml.safe_load_all(seed.read_text()))

    def test_disabled_and_rollback(self):
        self.assertEqual(render(self.offline), (self.offline,))
        for value in (1, "true", None):
            with self.assertRaises(ValueError):
                render(self.offline, enable=value)
        _, online = render(self.offline, enable=True)
        self.assertEqual(rollback(online), self.offline)
        online["specs"].pop()
        with self.assertRaises(ValueError):
            rollback(online)
        self.offline["spec"]["egressDeny"] = []
        with self.assertRaises(ValueError):
            render(self.offline, enable=True)

    def test_only_pilot_to_dns_and_relay(self):
        relay, isolation = render(self.offline, enable=True)
        self.assertEqual(isolation["metadata"], self.offline["metadata"])
        self.assertNotIn("spec", isolation)
        deny_in, wrong_vm, wrong_app, pilot = isolation["specs"]
        self.assertEqual(deny_in, {"endpointSelector": {}, "ingressDeny": [{"fromEntities": ["all"]}]})
        labels = {"k8s:catalog.re8ch.com/desktop": "catalog-662f6c7993fb8e3fe5802b98",
                  "k8s:kubevirt.io": "virt-launcher"}
        for rule, (key, value) in zip((wrong_vm, wrong_app), labels.items()):
            self.assertEqual(rule, {"endpointSelector": {"matchExpressions": [
                {"key": key, "operator": "NotIn", "values": [value]}]},
                "egressDeny": [{"toEntities": ["all"]}]})
        self.assertEqual(pilot["endpointSelector"], {"matchLabels": labels})
        dns, connect = pilot["egress"]
        ns = "k8s:io.kubernetes.pod.namespace"
        self.assertEqual(dns["toEndpoints"], [{"matchLabels": {
            ns: "kube-system", "k8s:app.kubernetes.io/name": "advanced-fabric-doh"}}])
        self.assertEqual(dns["toPorts"], [{
            "ports": [{"port": "53", "protocol": p} for p in ("UDP", "TCP")],
            "rules": {"dns": [{"matchName": "merchant-relay.re8ch-merchant.svc.cluster.local"}]}}])
        ports = [{"ports": [{"port": "18086", "protocol": "TCP"}]}]
        self.assertEqual(connect, {"toEndpoints": [{"matchLabels": {
            ns: "re8ch-merchant", "k8s:app": "merchant-relay"}}], "toPorts": ports})
        self.assertEqual(relay["metadata"]["namespace"], "re8ch-merchant")
        self.assertEqual(relay["spec"], {"endpointSelector": {"matchLabels": {"k8s:app": "merchant-relay"}},
            "ingress": [{"fromEndpoints": [{"matchLabels": {ns: "re8ch-desktop", **labels}}],
                         "toPorts": ports}]})
