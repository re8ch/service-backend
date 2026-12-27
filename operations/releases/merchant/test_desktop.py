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
                proxy = "mihomos-node-cn-local" in str(browser)
                self.assertEqual(proxy, slot == "a" and platform in {"meta", "youtube", "instagram", "tiktok"})
                self.assertNotIn("mihomos", str(agent))
                self.assertNotIn("steel", str(pod))
        probe = render("jd", "a", *images, canary=True)
        self.assertNotIn("persistentVolumeClaim", str(probe))
        self.assertNotIn("merchant-workspace'", str(probe))
        with self.assertRaises(ValueError):
            render("jd", "../", *images)
        with self.assertRaises(ValueError):
            render("jd", "a", "latest", images[1])
