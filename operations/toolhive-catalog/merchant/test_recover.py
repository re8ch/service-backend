from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import recover
import register
import rollout
import workload
from test_register import Catalog


class Recovery(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog()
        list(register.run(self.catalog, "register", "ab"))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)
        self.plan = register.plan("b")
        self.ref = self.plan["getWorkloadStatus"]["serviceRef"]
        self.op = "op_" + "b"*32
        self.image = "registry.re8ch.com/re8ch/merchant/merchant-b@sha256:" + "f"*64
        self.path = rollout.receipt_path(self.directory, "b", {})
        self.row = dict(operationId=self.op, imageRef=self.image)
        rollout.save(self.path, self.row)
        self.live = None
        self.problem = None
        self.writes = 0

    def call(self, path, body=None):
        if path in ("/context", "/services"):
            return self.catalog(path, body)
        if path == f"/builds/{self.op}?serviceRef=re8ch%2Fmerchant%2Fmerchant-b":
            return dict(self.row, serviceRef=self.ref, state="Ready")
        if path == "/workloads/status":
            if self.live is None:
                raise register.CatalogError(path, 404, b'{"error":"deployment not found"}')
            return self.live
        self.assertEqual(path, "/workloads/deploy")
        self.writes += 1
        if self.problem:
            raise self.problem
        self.live = dict(self.plan["getWorkloadStatus"], name=self.plan["workloadName"],
                         revision=dict(image=self.image, port=8787), ready=True, paused=False,
                         pauseRequested=False)
        return self.live

    def recover(self, resume=True, confirm=None):
        with patch.object(workload, "build_request", return_value={}), patch.object(rollout, "report"):
            return recover.run(self.call, "b", None, self.directory, resume, confirm)

    def test_single_account_without_rebuild_or_redeploy(self):
        self.assertEqual(self.recover(False), "absent")
        self.assertEqual(self.writes, 0)
        self.assertEqual(self.recover(), "ready")
        self.assertEqual(self.recover(), "ready")
        self.live["pauseRequested"] = True
        with self.assertRaises(ValueError):
            self.recover()
        self.live.update(pauseRequested=False, name="different")
        with self.assertRaises(ValueError):
            self.recover()
        self.assertEqual(self.writes, 1)

    def test_conflict_and_lost_response(self):
        rollout.save(self.path, dict(self.row, deploymentRequested=True))
        with self.assertRaises(ValueError):
            self.recover()
        self.assertEqual(self.writes, 0)
        self.problem = register.CatalogError("/workloads/deploy", 409,
            b'{"error":"expected one verified pull robot for image project"}')
        with self.assertRaisesRegex(register.CatalogError, "verified pull robot"):
            self.recover(True, self.op)
        self.problem = TimeoutError()
        with self.assertRaises(TimeoutError):
            self.recover(True, self.op)
        with self.assertRaises(ValueError):
            self.recover(True, self.op)
        self.assertEqual(self.writes, 2)

    def test_ambiguous_not_found_and_redaction(self):
        for raw in (b'{"error":"secret"}', b"secret", b'{"error":["secret"]}'):
            exc = register.CatalogError("/workloads/status", 404, raw)
            self.assertNotIn("secret", str(exc))
            with self.assertRaises(register.CatalogError):
                recover.status(unittest.mock.Mock(side_effect=exc), self.plan, self.image)
