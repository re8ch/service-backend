"""SubAccess publication boundary checks."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import DEFAULT_NODES


with tempfile.TemporaryDirectory() as directory:
    secret = Path(directory) / "hmac-key"
    secret.write_bytes(b"test-secret")
    with patch.dict(os.environ, {"HMAC_SECRET_PATH": str(secret)}):
        from app import PORTAL, subscription_nodes


class LockedPublicationTests(unittest.TestCase):
    def test_cluster_runtime_cannot_change_subscription_candidates(self):
        self.assertIs(subscription_nodes(), DEFAULT_NODES)

    def test_portal_keeps_supported_import_guidance(self):
        self.assertIn("v2rayN 的 Mihomo 核心", PORTAL)
        self.assertIn("${esc(j.mihomoURL)}</code>", PORTAL)


if __name__ == "__main__":
    unittest.main()
