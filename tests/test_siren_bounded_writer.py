import importlib.util
import io
import json
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import Mock, patch


ROOT = Path(__file__).resolve().parents[1]
DIR = ROOT / "operations/releases/tenant-platform-bootstrap/siren-payment-credentials"


def load(name):
    spec = importlib.util.spec_from_file_location(name, DIR / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


writer = load("bounded_writer")
receipt = "16e03d1b-4242-4936-8fe5-51ca929a4101"


class BoundedWriter(unittest.TestCase):
    def setUp(self):
        self.bootstrap = Mock(spec=writer.IsolatedBootstrap)
        self.grant = {
            "authority": "bounded-cloud-ssa", "identity": "siren-payment-credential-writer",
            "profile": writer.PROFILE_DIGEST, "admission_ready": True,
            "receipt": receipt, "cluster": "re8ch", "namespace": "payments",
            "target": "siren-stripe-live", "uid": "aae69568-4b21-4710-bdab-c96ef4341f24",
            "resource_version": "123", "revision": "a" * 40, "run_id": "11", "run_attempt": "1",
            "claims": dict(json.loads(writer.PROFILE.read_text())["trigger"],
                           sha="a" * 40, run_id="11", run_attempt="1", iat=90, exp=350),
            "issued": 95, "expires": 220,
        }
        self.bootstrap.consume.return_value = self.grant
        self.bootstrap.material.side_effect = lambda _, names: dict.fromkeys(names, b"fixture")
        self.bootstrap.writer_token.return_value = "fixture-token"
        self.clock = self.enterContext(patch.object(writer.time, "time", return_value=100))
        self.enterContext(patch.object(writer.ssl, "SSLContext"))
        self.https = self.enterContext(patch.object(writer.http.client, "HTTPSConnection"))
        self.conn = self.https.return_value.__enter__.return_value
        self.response = self.conn.getresponse.return_value.__enter__.return_value
        self.response.status = 200

    def run_once(self):
        stream = io.StringIO()
        with redirect_stdout(stream), redirect_stderr(stream):
            result = writer.apply_once(self.bootstrap, receipt)
        self.assertEqual(stream.getvalue(), "")
        self.response.read.assert_not_called()
        return result

    def test_fixed_existing_object_patch(self):
        for target, keys in load("preflight").TARGETS.items():
            name = target.split("/")[1]
            self.grant["target"] = name
            self.assertEqual(self.run_once(), "accepted")
            self.bootstrap.consume.assert_called_with(receipt, writer.PROFILE_DIGEST)
            self.bootstrap.material.assert_called_with(receipt, tuple("SIREN_" + k for k in keys))
            self.assertEqual(self.https.call_args.args, ("kubernetes.default.svc",))
            method, path, body, headers = self.conn.request.call_args.args
            self.assertEqual(method, "PATCH")
            self.assertEqual(path, f"/api/v1/namespaces/payments/secrets/{name}"
                             "?fieldManager=bounded-cloud-ssa-siren-payment-credentials&fieldValidation=Strict")
            self.assertEqual(headers["Content-Type"], "application/apply-patch+yaml")
            self.assertIn("PartialObjectMetadata", headers["Accept"])
            self.assertEqual(json.loads(body), {
                "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                "metadata": {"namespace": "payments", "name": name, "uid": self.grant["uid"],
                             "resourceVersion": "123"},
                "data": dict.fromkeys(keys, "Zml4dHVyZQ=="),
            })

    def test_no_material_before_authorization(self):
        for field, value in (
            ("receipt", ""), ("target", "payment-registry-secrets"), ("namespace", "other"),
            ("identity", "re8ch:release-executor:identity-access"), ("cluster", "other"),
            ("revision", "b" * 40), ("run_attempt", "2"), ("uid", ""), ("resource_version", "0"),
            ("admission_ready", False), ("profile", ""), ("issued", 101), ("expires", 100),
            ("expires", 396),
        ):
            with patch.dict(self.grant, {field: value}):
                self.assertEqual(self.run_once(), "rejected")
        for field in self.grant["claims"]:
            with patch.dict(self.grant["claims"], {field: "wrong"}):
                self.assertEqual(self.run_once(), "rejected")
        self.bootstrap.material.assert_not_called()
        self.https.assert_not_called()

    def test_no_partial_or_extra_fields(self):
        keys = ["SIREN_" + k for k in writer.KEYS["siren-stripe-live"]]
        for supplied in ({}, dict.fromkeys(keys + ["OTHER"], b"x"),
                         dict.fromkeys(keys, b""), dict.fromkeys(keys, b"x\x00")):
            self.bootstrap.material.side_effect = None
            self.bootstrap.material.return_value = supplied
            self.assertEqual(self.run_once(), "rejected")
        self.https.assert_not_called()

    def test_expiry_during_connection(self):
        self.clock.side_effect = [100, 221]
        self.assertEqual(self.run_once(), "rejected")
        self.conn.request.assert_not_called()

    def test_ambiguous_submission_never_retries_or_exposes_errors(self):
        self.bootstrap.consume.side_effect = [self.grant, PermissionError("spent fixture")]
        self.conn.getresponse.side_effect = TimeoutError("private fixture")
        self.assertEqual(self.run_once(), "unknown")
        self.assertEqual(self.run_once(), "rejected")
        self.conn.request.assert_called_once()
        self.bootstrap.material.assert_called_once()

    def test_conflict_and_create_are_not_success(self):
        for status, result in [(403, "rejected"), (409, "rejected"), (201, "unknown"), (503, "unknown")]:
            self.response.status = status
            self.assertEqual(self.run_once(), result)


if __name__ == "__main__":
    unittest.main()
