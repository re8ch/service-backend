import unittest
from .desktop import render, PAGES


class Desktop(unittest.TestCase):
    def test_isolation(self):
        images = ["ghcr.io/8iops/merchant-" + product + "@sha256:" + "a"*64
                  for product in ("browser", "stagehand")]
        seen = set()
        for platform in PAGES:
            for slot in ("a", "b"):
                spec = render(platform, slot, *images)["spec"]
                self.assertEqual(spec["strategy"]["type"], "Recreate")
                pod = spec["template"]["spec"]
                self.assertFalse(pod["automountServiceAccountToken"])
                claim = pod["volumes"][0]["persistentVolumeClaim"]["claimName"]
                self.assertNotIn(claim, seen)
                seen.add(claim)
                browser, agent = pod["containers"]
                self.assertEqual(browser["volumeMounts"][0]["subPath"], "headed")
                self.assertEqual([m["name"] for m in agent["volumeMounts"]], ["ui", "tls"])
                self.assertEqual(browser["env"][0]["value"], PAGES[platform]["home"])
                proxy = "merchant-relay" in str(browser)
                self.assertEqual(proxy, slot == "a" and platform in {"meta", "youtube", "instagram", "tiktok"})
                self.assertNotIn("merchant-relay", str(agent))
                self.assertNotIn("steel", str(pod))
        probe = render("jd", "a", *images, canary=True)
        self.assertNotIn("persistentVolumeClaim", str(probe))
        self.assertNotIn("merchant-workspace'", str(probe))
        with self.assertRaises(ValueError):
            render("jd", "../", *images)
        with self.assertRaises(ValueError):
            render("jd", "a", "latest", images[1])

class Relay(unittest.TestCase):
    def test_routes_match_policy(self):
        from pathlib import Path
        import yaml
        from .relay import render as relay
        from .desktop import RELAY_PORTS
        with self.assertRaises(ValueError):
            relay("ghcr.io/8iops/merchant-relay:latest")
        svc, deploy = relay("ghcr.io/8iops/merchant-relay@sha256:" + "a"*64)
        self.assertEqual(svc["spec"]["selector"], deploy["spec"]["selector"]["matchLabels"])
        ports = {p["name"]: p["targetPort"] for p in svc["spec"]["ports"]}
        self.assertEqual(ports, RELAY_PORTS)
        self.assertEqual(len(set(ports.values())), 4)
        seed = Path(__file__).resolve().parents[1] / "platform-root-seed" / "merchant-relay.yaml"
        policies = list(yaml.safe_load_all(seed.read_text()))
        self.assertEqual(len(policies), 5)
        for policy, rule in zip(policies[:4], policies[4]["spec"]["ingress"], strict=True):
            src = policy["spec"]["endpointSelector"]
            self.assertEqual(rule["fromEndpoints"], [src])
            self.assertEqual(src["matchLabels"]["k8s:account"], "a")
            network = policy["spec"]["egress"][1]
            self.assertEqual(network["toEndpoints"], [policies[4]["spec"]["endpointSelector"]])
            self.assertEqual(rule["toPorts"], network["toPorts"])
            self.assertEqual(int(rule["toPorts"][0]["ports"][0]["port"]), ports[src["matchLabels"]["k8s:platform"]])
