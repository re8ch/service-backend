"""SubAccess publication boundary checks."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core import Node, Publication, PublicationManifest, PublicationUnavailable


with tempfile.TemporaryDirectory() as directory:
    secret = Path(directory) / "hmac-key"
    secret.write_bytes(b"test-secret")
    manifest = Path(__file__).with_name("publication-manifest.json")
    with patch.dict(os.environ, {"HMAC_SECRET_PATH": str(secret),
                                 "PUBLICATION_MANIFEST_PATH": str(manifest)}):
        from app import (HMAC_SECRET, Handler, OAUTH_AUTHORIZE_URL, OAUTH_BACKEND_URL, PORTAL,
                         checked_subscription, publication_manifest, published_status_nodes,
                         subscription_links, subscription_nodes)
from core import issue_token, verify_token


class LockedPublicationTests(unittest.TestCase):
    def test_cluster_runtime_cannot_change_subscription_candidates(self):
        self.assertEqual([node.node_id for node in subscription_nodes()], [
            "direct-la-anytls", "direct-la-hysteria2", "direct-kl-anytls", "direct-cn-anytls"
        ])
        self.assertEqual(publication_manifest().version, "20261203-independent-publication-2")

    def test_portal_keeps_supported_import_guidance(self):
        self.assertIn("v2rayN 的 Mihomo 核心", PORTAL)
        self.assertIn("${esc(j.mihomoURL)}</code>", PORTAL)
        self.assertIn("j.v2boxURL?", PORTAL)

    def test_v2box_links_exist_only_for_accepted_hysteria2(self):
        anytls = Node("a", "A", Publication("anytls", "a.example", 443, "a.example"), "us",
                      "https://github.com/re8ch/service-backend/issues/1", "2026-12-03T00:00:00Z",
                      "external-android", 100, "preferred", 1)
        links = subscription_links("https://sub.example/s/token", PublicationManifest("v1", (anytls,)))
        self.assertNotIn("v2boxURL", links)
        hysteria = Node("h", "H", Publication("hysteria2", "h.example", 443, "h.example"), "us",
                        "https://github.com/re8ch/service-backend/issues/1", "2026-12-03T00:00:00Z",
                        "external-android", 100, "backup", 2)
        links = subscription_links("https://sub.example/s/token", PublicationManifest("v1", (anytls, hysteria)))
        self.assertEqual(links["v2boxURL"], "https://sub.example/s/token/v2box.txt")

    def test_server_side_identity_calls_stay_inside_main_cluster(self):
        self.assertEqual(OAUTH_BACKEND_URL,
                         "http://supabase-identity-auth.supabase-identity.svc.cluster.local:9999")
        self.assertEqual(OAUTH_AUTHORIZE_URL, "https://auth.re8ch.com/auth/v1/oauth/authorize")
        self.assertNotIn("netbird", OAUTH_AUTHORIZE_URL.lower())
        self.assertNotIn("access.re8ch.com", OAUTH_AUTHORIZE_URL.removeprefix("https://auth.re8ch.com"))

    def test_status_reports_static_acceptance_without_claiming_runtime_health(self):
        nodes = published_status_nodes()
        self.assertEqual(len(nodes), 4)
        self.assertTrue(all(node["accepted"] is True for node in nodes))
        self.assertTrue(all(node["healthy"] is None for node in nodes))

    def test_stable_error_envelope_does_not_expose_exception_class(self):
        handler = object.__new__(Handler)
        with patch.object(handler, "json") as send:
            handler.error(503, "PUBLICATION_UNAVAILABLE", "no accepted publications")
        send.assert_called_once_with(503, {"code": "PUBLICATION_UNAVAILABLE",
                                           "error": "no accepted publications"})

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
