import importlib.util
from pathlib import Path
import unittest

path = Path(__file__).resolve().parents[1] / "operations/public-sites/product_operations.py"
spec = importlib.util.spec_from_file_location("product_operations", path)
ops = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ops)


class ProductOperationsTest(unittest.TestCase):
    def test_routes(self):
        products = ops.load()
        rows = {line.split("|")[1].strip(): line for line in ops.report(products)}
        self.assertIn("Private intake", rows["siren"])
        self.assertNotIn("Private intake", rows["public-edge"])
        self.assertNotIn("github.com", rows["compocv"])
        self.assertEqual(products["siren"]["analyticsId"], "siren-observability-tools")
        self.assertEqual(products["rover"]["origins"], [])

    def test_drift(self):
        with self.assertRaises(ValueError):
            ops.registry([], {"sites": {"extra": {}}, "external": {}})
        product = dict(model="open", owner="a/b", name="A", lifecycle="active", url="https://example.org")
        for invalid in [dict(owner=""), dict(url="http://example.org"), dict(model="unknown")]:
            with self.assertRaises(ValueError):
                ops.registry([], {"sites": {}, "external": {"a": {**product, **invalid}}})
        with self.assertRaises(ValueError):
            ops.registry([], {"sites": {}, "external": {"a": product, "b": product}})
