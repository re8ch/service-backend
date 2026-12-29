import hashlib
import unittest

from .codex_owner import check_scope, render


class CodexOwner(unittest.TestCase):
    ref = "re8ch/merchant/codex-owner"
    namespace = "re8ch-merchant-owner"
    name = "catalog-" + hashlib.sha256(ref.encode()).hexdigest()[:24]

    def test_requires_private_owner_scope(self):
        service = {"service_ref": self.ref, "owner_tenant_ref": "re8ch"}
        capabilities = {"tenantRef": "re8ch", "readyNamespaces": [self.namespace], "nativeAccess": True}
        check_scope(service, capabilities)
        for change in ({"owner_tenant_ref": "admin"}, {"service_ref": "re8ch/merchant/desktop-a"}):
            with self.assertRaises(ValueError):
                check_scope(service | change, capabilities)
        for change in ({"tenantRef": "admin"}, {"nativeAccess": 1},
                       {"readyNamespaces": ["re8ch-merchant"]}, {"readyNamespaces": self.namespace}):
            with self.assertRaises(ValueError):
                check_scope(service, capabilities | change)

    def test_closed_by_default(self):
        policy, account, home = render()
        self.assertEqual([obj["kind"] for obj in (policy, account, home)],
                         ["CiliumNetworkPolicy", "ServiceAccount", "PersistentVolumeClaim"])
        for obj in (policy, account, home):
            self.assertEqual(obj["metadata"]["namespace"], self.namespace)
        self.assertEqual(account["metadata"]["name"], self.name)
        self.assertFalse(account["automountServiceAccountToken"])
        self.assertEqual(home["metadata"]["name"], self.name + "-home")
        self.assertEqual(home["spec"]["accessModes"], ["ReadWriteOncePod"])
        self.assertEqual(home["spec"]["storageClassName"], "rbd-r640")
        self.assertEqual(home["spec"]["resources"], {"requests": {"storage": "5Gi"}})
        self.assertEqual(home["spec"]["volumeMode"], "Filesystem")
        self.assertEqual(set(home["spec"]), {"accessModes", "storageClassName", "volumeMode", "resources"})
        self.assertEqual(policy["specs"], [{"endpointSelector": {},
            "ingressDeny": [{"fromEntities": ["all"]}], "egressDeny": [{"toEntities": ["all"]}]}])
        for flag in (1, "true", None):
            with self.assertRaises(ValueError):
                render(enable_identity=flag)

    def test_exact_identity_transport(self):
        policy, account, home = render(enable_identity=True)
        self.assertEqual((account, home), render()[1:])
        deny, wrong_name, wrong_sa, allow = policy["specs"]
        self.assertEqual(deny, {"endpointSelector": {}, "ingressDeny": [{"fromEntities": ["all"]}]})
        keys = ("k8s:app.kubernetes.io/name", "k8s:io.cilium.k8s.policy.serviceaccount")
        for key, rule in zip(keys, (wrong_name, wrong_sa)):
            self.assertEqual(rule, {"endpointSelector": {"matchExpressions": [
                {"key": key, "operator": "NotIn", "values": [self.name]}]},
                "egressDeny": [{"toEntities": ["all"]}]})
        self.assertEqual(allow["endpointSelector"]["matchLabels"], dict.fromkeys(keys, self.name))
        dns, *tls, local = allow["egress"]
        self.assertEqual(local, {"toEntities": ["host"], "toPorts": [{
            "ports": [{"port": "443", "protocol": "TCP"}],
            "serverNames": ["re8ch-merchant-portal.apps.re8ch.com"]}]})
        hosts = ["db-rw.re8ch.com", "auth.re8ch.com", "re8ch-merchant-portal.apps.re8ch.com"]
        self.assertEqual(dns["toEndpoints"], [{"matchLabels": {
            "k8s:io.kubernetes.pod.namespace": "kube-system",
            "k8s:app.kubernetes.io/name": "advanced-fabric-doh"}}])
        self.assertEqual(dns["toPorts"], [{"ports": [{"port": "53", "protocol": p} for p in ("UDP", "TCP")],
                                        "rules": {"dns": [{"matchName": h} for h in hosts]}}])
        self.assertEqual(tls, [{"toFQDNs": [{"matchName": h}], "toPorts": [{
            "ports": [{"port": "443", "protocol": "TCP"}], "serverNames": [h]}]} for h in hosts])

    def test_console_is_separate_exact_portal_only_opt_in(self):
        for flags in ({"enable_console": True}, {"enable_console": 1, "enable_identity": True}):
            with self.assertRaises(ValueError):
                render(**flags)
        owner, account, home, peer = render(enable_identity=True, enable_console=True)
        self.assertEqual((account, home), render()[1:])
        namespace = "k8s:io.kubernetes.pod.namespace"
        sa = "k8s:io.cilium.k8s.policy.serviceaccount"
        portal = {namespace: "re8ch-merchant", "k8s:app": "merchant-portal", sa: "merchant-portal"}
        ports = [{"ports": [{"port": "5900", "protocol": "TCP"}]}]
        deny, wrong_name, wrong_sa, allow = owner["specs"]
        for rule in (wrong_name, wrong_sa):
            self.assertEqual(rule["ingressDeny"], [{"fromEntities": ["all"]}])
        self.assertEqual(len(deny["ingressDeny"]), 4)
        self.assertEqual(allow["ingress"], [{"fromEndpoints": [{"matchLabels": portal}], "toPorts": ports}])
        self.assertEqual(peer["metadata"]["namespace"], portal[namespace])
        self.assertEqual(peer["spec"]["endpointSelector"]["matchLabels"], {"k8s:app": "merchant-portal", sa: "merchant-portal"})
        self.assertEqual(peer["spec"]["egress"], [{"toEndpoints": [{"matchLabels": {
            namespace: self.namespace, "k8s:app.kubernetes.io/name": self.name, sa: self.name}}], "toPorts": ports}])
