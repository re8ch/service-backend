import contextlib
import io
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs

import register
import rollout
from test_register import Catalog


class Rollout(unittest.TestCase):
    def setUp(self):
        self.catalog = Catalog()
        list(register.run(self.catalog, "register", "ab"))
        self.builds = []
        self.deployments = []
        self.lost = False

    def call(self, path, body=None):
        if path in ("/context", "/services"):
            return self.catalog(path, body)
        if path == "/builds":
            ref = body["serviceRef"]
            self.builds.append(ref)
            if self.lost:
                raise TimeoutError
            return dict(serviceRef=ref, operationId="op_" + ref[-1] * 32, state="Pending")
        if path.startswith("/builds/"):
            ref = parse_qs(path.split("?")[1])["serviceRef"][0]
            return dict(serviceRef=ref, operationId="op_" + ref[-1] * 32, state="Ready",
                        imageRef=self.image(ref))
        self.assertIn(path, ("/workloads/deploy", "/workloads/status"))
        ref = body["serviceRef"]
        if path == "/workloads/deploy":
            self.assertEqual(len(self.builds), 2)
            self.deployments.append(ref)
        return dict(serviceRef=ref, name=register.plan(ref[-1])["workloadName"],
                    namespace="re8ch-default", revision=dict(image=self.image(ref), port=8787),
                    paused=False, ready=True)

    @staticmethod
    def image(ref):
        return "workload-images.service.re8ch.com/re8ch/workloads/" + ref + "@sha256:" + ref[-1]*64

    def run_at(self, tmp):
        def build(slot, _source):
            return {"serviceRef": register.draft(slot)["serviceRef"], "files": {"Dockerfile": "FROM scratch"}}
        with patch.object(rollout.workload, "build_request", build), contextlib.redirect_stdout(io.StringIO()):
            rollout.rollout(self.call, None, Path(tmp), timeout=2, delay=0)

    def test_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.run_at(tmp)
            self.run_at(tmp)
            self.assertEqual(len(self.builds), 2)
            self.assertEqual(self.builds, self.deployments)

    def test_no_retry_after_lost_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.lost = True
            with self.assertRaises(TimeoutError):
                self.run_at(tmp)
            self.lost = False
            with self.assertRaises(ValueError):
                self.run_at(tmp)
            self.assertEqual(len(self.builds), 1)
            self.assertFalse(self.deployments)
