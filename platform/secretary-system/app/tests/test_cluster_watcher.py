import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))

from secretary import cluster_watcher


class ClusterWatcherTest(unittest.TestCase):
    def test_observation_is_deterministic_and_does_not_request_delivery(self):
        with patch.dict(os.environ, {"SECRETARY_WEBHOOK_SECRET": "test"}), \
             patch.object(cluster_watcher, "request_json", return_value={}) as request_json:
            cluster_watcher.observe("node/test", "2026-09-14T00:00:00Z", "high", "not ready", "node-test")
        payload = request_json.call_args.kwargs["body"]
        self.assertNotIn("notification_email", payload)
        self.assertTrue(payload["idempotency_key"].startswith("cluster-health:"))
        self.assertTrue(payload["interaction_id"].startswith("cluster-health:"))



class NodeImpactTest(unittest.TestCase):
    def test_node_state_is_only_evidence(self):
        # Service loss and core role are evaluated by Siren, not this observer.
        for state in ("True", "False", "Unknown", None):
            conditions = [] if state is None else [{"type":"Ready", "status":state}]
            node = {"metadata":{"name":"worker"}, "status":{"conditions":conditions}}
            with patch("builtins.open", unittest.mock.mock_open(read_data="test")), \
                 patch.object(cluster_watcher, "request_json", return_value={"items":[node]}) as req:
                cluster_watcher.observe_nodes()
                self.assertEqual(req.call_count, 1 if state == "True" else 2)
                if state != "True":
                    self.assertEqual(req.call_args.kwargs["body"]["metadata"]["severity"], "info")
                    self.assertTrue(req.call_args.args[0].endswith("/observations"))


if __name__ == "__main__":
    unittest.main()


class RecoveryTest(unittest.TestCase):
    def test_debounce(self):
        with patch.object(cluster_watcher, "observe") as record:
            state = {}
            for ok in (False, True, False, False, False, False, True, True, True):
                cluster_watcher.sample(state, "test", ok)
            self.assertEqual(record.call_count, 2)
            a, b = record.call_args_list
            self.assertEqual(a.args[1], b.args[1])
            self.assertTrue(b.kwargs["recovered"])
