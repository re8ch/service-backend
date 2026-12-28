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
                self.assertEqual(proxy, slot == "a" and platform in {"meta", "youtube", "instagram", "tiktok", "metricool"})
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
        self.assertEqual(ports, {"meta": 18081, "youtube": 18082, "instagram": 18083, "tiktok": 18084, "metricool": 18085})
        seed = Path(__file__).resolve().parents[1] / "platform-root-seed" / "merchant-relay.yaml"
        policies = list(yaml.safe_load_all(seed.read_text()))
        self.assertEqual(len(policies), 5)
        metricool, listener = yaml.safe_load_all(seed.with_name("merchant-metricool.yaml").read_text())
        self.assertNotIn("egress", listener["spec"])
        self.assertEqual(listener["spec"]["endpointSelector"], policies[4]["spec"]["endpointSelector"])
        self.assertEqual(metricool["spec"]["egress"][0], policies[0]["spec"]["egress"][0])
        sources = policies[:4] + [metricool]
        ingress = policies[4]["spec"]["ingress"] + listener["spec"]["ingress"]
        self.assertEqual({p["spec"]["endpointSelector"]["matchLabels"]["k8s:platform"] for p in sources}, set(ports))
        for policy, rule in zip(sources, ingress, strict=True):
            src = policy["spec"]["endpointSelector"]
            self.assertEqual(rule["fromEndpoints"], [src])
            self.assertEqual(src["matchLabels"]["k8s:account"], "a")
            network = policy["spec"]["egress"][1]
            self.assertEqual(network["toEndpoints"], [policies[4]["spec"]["endpointSelector"]])
            self.assertEqual(rule["toPorts"], network["toPorts"])
            self.assertEqual(int(rule["toPorts"][0]["ports"][0]["port"]), ports[src["matchLabels"]["k8s:platform"]])
