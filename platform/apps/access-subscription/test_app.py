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
        from app import (HMAC_SECRET, OAUTH_AUTHORIZE_URL, OAUTH_BACKEND_URL, PORTAL,
                         checked_subscription, published_status_nodes, subscription_nodes)
from core import issue_token, verify_token


class LockedPublicationTests(unittest.TestCase):
    def test_cluster_runtime_cannot_change_subscription_candidates(self):
        self.assertIs(subscription_nodes(), DEFAULT_NODES)

    def test_portal_keeps_supported_import_guidance(self):
        self.assertIn("v2rayN 的 Mihomo 核心", PORTAL)
        self.assertIn("${esc(j.mihomoURL)}</code>", PORTAL)

    def test_server_side_identity_calls_stay_inside_main_cluster(self):
        self.assertEqual(OAUTH_BACKEND_URL,
                         "http://supabase-identity-auth.supabase-identity.svc.cluster.local:9999")
        self.assertEqual(OAUTH_AUTHORIZE_URL, "https://auth.re8ch.com/auth/v1/oauth/authorize")
        self.assertNotIn("netbird", OAUTH_AUTHORIZE_URL.lower())
        self.assertNotIn("access.re8ch.com", OAUTH_AUTHORIZE_URL.removeprefix("https://auth.re8ch.com"))

    def test_status_exposes_only_reviewed_publications(self):
        nodes = published_status_nodes()
        self.assertEqual(len(nodes), 4)
        self.assertNotIn("access.re8ch.com", {node["server"] for node in nodes})
        self.assertNotIn("179.253.231.159", {node["server"] for node in nodes})
        self.assertNotIn("2.28.106.230", {node["server"] for node in nodes})
        self.assertTrue(all(node["qualified"] and node["healthy"] for node in nodes))
        self.assertFalse(any("netbird" in str(node).lower() for node in nodes))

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
        self.assertEqual(renewed_record["previousTokenHash"], __import__("hashlib").sha256(token.encode()).hexdigest())

    def test_expired_predecessor_retry_returns_same_renewal(self):
        token = issue_token(HMAC_SECRET, "hliu74", "mac", ttl_days=1, now=100)
        payload = verify_token(HMAC_SECRET, token, now=101)
        devices = {payload["jti"]: {"subject": "hliu74", "name": "mac", "enabled": True,
                                    "tokenHash": __import__("hashlib").sha256(token.encode()).hexdigest()}}

        def update(mutator):
            return mutator(devices)

        with patch("app.time.time", return_value=100 + 86400 + 10), \
             patch("app.devices_state", return_value=devices), \
             patch("app.member_for", return_value={"authorized": True}), \
             patch("app.update_devices", side_effect=update):
            first = checked_subscription(f"/s/{token}/shadowrocket.conf")
            second = checked_subscription(f"/s/{token}/shadowrocket.conf")
        self.assertEqual(first[0], second[0])
        self.assertEqual(first[1], second[1])
        self.assertEqual(devices[payload["jti"]]["tokenHash"],
                         __import__("hashlib").sha256(first[0].encode()).hexdigest())

    def test_expired_legacy_client_recovers_after_untracked_renewal(self):
        token = issue_token(HMAC_SECRET, "hliu74", "mac", ttl_days=1, now=100)
        payload = verify_token(HMAC_SECRET, token, now=101)
        devices = {payload["jti"]: {"subject": "hliu74", "name": "mac", "enabled": True,
                                    "tokenHash": "untracked-renewal"}}

        def update(mutator):
            return mutator(devices)

        with patch("app.time.time", return_value=100 + 86400 + 10), \
             patch("app.devices_state", return_value=devices), \
             patch("app.member_for", return_value={"authorized": True}), \
             patch("app.update_devices", side_effect=update):
            renewed, renewed_payload, renewed_record, _suffix = checked_subscription(
                f"/s/{token}/shadowrocket.conf")
        self.assertEqual(renewed_payload["jti"], payload["jti"])
        self.assertEqual(renewed_record["tokenHash"],
                         __import__("hashlib").sha256(renewed.encode()).hexdigest())
        self.assertEqual(renewed_record["previousTokenHash"],
                         __import__("hashlib").sha256(token.encode()).hexdigest())

    def test_expired_legacy_token_must_match_device_identity(self):
        token = issue_token(HMAC_SECRET, "hliu74", "mac", ttl_days=1, now=100)
        payload = verify_token(HMAC_SECRET, token, now=101)
        devices = {payload["jti"]: {"subject": "hliu74", "name": "other", "enabled": True,
                                    "tokenHash": "untracked-renewal"}}
        with patch("app.time.time", return_value=100 + 86400 + 10), \
             patch("app.devices_state", return_value=devices):
            with self.assertRaises(PermissionError):
                checked_subscription(f"/s/{token}/shadowrocket.conf")

    def test_predecessor_retry_cannot_override_later_rotation(self):
        token = issue_token(HMAC_SECRET, "hliu74", "mac", ttl_days=1, now=100)
        payload = verify_token(HMAC_SECRET, token, now=101)
        devices = {payload["jti"]: {"subject": "hliu74", "name": "mac", "enabled": True,
                                    "tokenHash": __import__("hashlib").sha256(token.encode()).hexdigest()}}

        def update(mutator):
            return mutator(devices)

        now = 100 + 86400 + 10
        with patch("app.time.time", return_value=now), \
             patch("app.devices_state", return_value=devices), \
             patch("app.member_for", return_value={"authorized": True}), \
             patch("app.update_devices", side_effect=update):
            checked_subscription(f"/s/{token}/shadowrocket.conf")
            devices[payload["jti"]]["tokenHash"] = "rotated"
            with self.assertRaises(PermissionError):
                checked_subscription(f"/s/{token}/shadowrocket.conf")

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
