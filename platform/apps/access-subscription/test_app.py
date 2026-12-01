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
        from app import HMAC_SECRET, PORTAL, checked_subscription, subscription_nodes
from core import issue_token, verify_token


class LockedPublicationTests(unittest.TestCase):
    def test_cluster_runtime_cannot_change_subscription_candidates(self):
        self.assertIs(subscription_nodes(), DEFAULT_NODES)

    def test_portal_keeps_supported_import_guidance(self):
        self.assertIn("v2rayN 的 Mihomo 核心", PORTAL)
        self.assertIn("${esc(j.mihomoURL)}</code>", PORTAL)

    def test_expired_enabled_device_renews_in_place(self):
        token = issue_token(HMAC_SECRET, "hliu74", "mac", ttl_days=1, now=100)
        payload = verify_token(HMAC_SECRET, token, now=101)
        record = {"subject": "hliu74", "name": "mac", "enabled": True,
                  "tokenHash": __import__("hashlib").sha256(token.encode()).hexdigest()}
        devices = {payload["jti"]: record}

        def update(mutator):
            return mutator(devices)

        with patch("app.time.time", return_value=100 + 86400 + 10), \
             patch("app.devices_state", return_value=devices), \
             patch("app.member_for", return_value={"authorized": True}), \
             patch("app.update_devices", side_effect=update):
            renewed, renewed_payload, renewed_record, suffix = checked_subscription(
                f"/s/{token}/shadowrocket.conf")
        self.assertNotEqual(renewed, token)
        self.assertEqual(renewed_payload["jti"], payload["jti"])
        self.assertEqual(suffix, "/shadowrocket.conf")
        self.assertEqual(renewed_record["tokenHash"], __import__("hashlib").sha256(renewed.encode()).hexdigest())

    def test_expired_revoked_device_does_not_renew(self):
        token = issue_token(HMAC_SECRET, "hliu74", "mac", ttl_days=1, now=100)
        payload = verify_token(HMAC_SECRET, token, now=101)
        devices = {payload["jti"]: {"subject": "hliu74", "enabled": False,
                                    "tokenHash": __import__("hashlib").sha256(token.encode()).hexdigest()}}
        with patch("app.time.time", return_value=100 + 86400 + 10), \
             patch("app.devices_state", return_value=devices):
            with self.assertRaises(PermissionError):
                checked_subscription(f"/s/{token}/shadowrocket.conf")


if __name__ == "__main__":
    unittest.main()
