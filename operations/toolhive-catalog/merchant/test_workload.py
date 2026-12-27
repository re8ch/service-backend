import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import register
import workload
from test_register import Catalog


class WorkloadTests(unittest.TestCase):
    def setUp(self):
        self.drafts = Catalog()
        list(register.run(self.drafts, "register", register.SLOTS))
        self.op = "op_" + "f" * 32
        self.ref = register.draft("a")["serviceRef"]
        self.image = "workload-images.service.re8ch.com/re8ch/workloads/" + self.ref + "@sha256:" + "0" * 64
        self.writes = []
        self.receipt = dict(serviceRef=self.ref, operationId=self.op, state="Ready", imageRef=self.image)

    def call(self, path, body=None):
        if path in ("/services", "/context"):
            return self.drafts(path, body)
        if path == "/builds/" + self.op + "?serviceRef=re8ch%2Fmerchant%2Fmerchant-a":
            return self.receipt
        self.writes.append((path, body))
        if path == "/builds":
            return dict(self.receipt, state="Pending")
        self.assertEqual(path, "/workloads/deploy")
        return {"serviceRef": self.ref, "namespace": "re8ch-default", "name": register.plan("a")["workloadName"],
                "revision": {"image": self.image, "port": 8787}}

    def test_only_reviewed_files_and_pinned_account(self):
        source = {"Dockerfile": "FROM scratch\nARG WORKSPACE\n", "main.go": "package main\n"}
        approved = {k: hashlib.sha256(v.encode()).hexdigest() for k, v in source.items()}
        with tempfile.TemporaryDirectory() as tmp, patch.object(workload, "SOURCE", approved):
            for k, v in source.items():
                (Path(tmp) / k).write_text(v)
            (Path(tmp) / "private").write_text("not for upload")
            self.assertEqual(workload.run(self.call, "a", "build", tmp)["state"], "Pending")
            body = self.writes[0][1]
            self.assertEqual(set(body["files"]), set(source))
            self.assertIn("ARG WORKSPACE=a", body["files"]["Dockerfile"])
            (Path(tmp) / "main.go").write_text("changed")
            with self.assertRaises(ValueError):
                workload.run(self.call, "a", "build", tmp)
            self.assertEqual(len(self.writes), 1)

    def test_deploy_one_entry_without_exposure(self):
        result = workload.run(self.call, "a", "deploy", operation=self.op, expected_image=self.image)
        self.assertEqual(result["rollout"], "submitted")
        self.assertEqual(self.writes, [("/workloads/deploy", dict(serviceRef=self.ref,
                          namespace="re8ch-default", image=self.image, port=8787, runtime="native"))])

    def test_mismatch_rejected_before_deploy(self):
        original = self.receipt
        for change in ({"operationId": "op_" + "1" * 32}, {"state": "Pending"},
                       {"serviceRef": self.ref+"bad"}, {"imageRef": self.image.replace("merchant-a", "merchant-b")},
                       {"imageRef": self.image.split("@")[0]+":latest"}):
            self.receipt = dict(original, **change)
            with self.assertRaises(ValueError):
                workload.run(self.call, "a", "deploy", operation=self.op, expected_image=self.receipt["imageRef"])
        self.receipt = original
        self.drafts.rows.pop()
        with self.assertRaises(ValueError):
            workload.run(self.call, "a", "deploy", operation=self.op, expected_image=self.image)
        self.assertFalse(self.writes)
