import json
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]


class AgentRenderingRuntimeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = list(yaml.safe_load_all(
            (ROOT / "clusters/re8ch/components/agent-rendering/runtime.yaml").read_text()))

    def item(self, kind, name):
        return next(item for item in self.docs if item["kind"] == kind and item["metadata"]["name"] == name)

    def test_images_are_immutable_and_gateway_is_local(self):
        deployment = self.item("Deployment", "comfyui-amd")
        containers = {item["name"]: item for item in deployment["spec"]["template"]["spec"]["containers"]}
        self.assertEqual(set(containers), {"comfyui", "gateway"})
        self.assertTrue(all("@sha256:" in item["image"] for item in containers.values()))
        env = {item["name"]: item["value"] for item in containers["gateway"]["env"]}
        self.assertEqual(env["COMFY_URL"], "http://127.0.0.1:8188")
        self.assertTrue(containers["gateway"]["securityContext"]["runAsNonRoot"])
        self.assertFalse(deployment["spec"]["template"]["spec"]["automountServiceAccountToken"])

    def test_gateway_is_bounded(self):
        config = self.item("ConfigMap", "comfyui-agent")["data"]
        self.assertIn("maxWidth", config["gateway.py"])
        self.assertIn("request body must be between", config["gateway.py"])
        contract = json.loads(config["three-render-two-v1.json"])
        self.assertEqual(contract["status"], "control-input-contract")
        self.assertIn("lineArt", contract["required"])

    def test_legacy_gateway_is_scaled_down(self):
        self.assertEqual(self.item("Deployment", "comfyui-agent-r640")["spec"]["replicas"], 0)
        service = self.item("Service", "comfyui-agent")
        self.assertEqual(service["spec"]["selector"], {"app": "comfyui-amd"})


if __name__ == "__main__":
    unittest.main()
