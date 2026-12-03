import base64
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from core import (MONTHLY_SOFT_LIMIT, Node, Publication, PublicationUnavailable, authorization,
                  canonical_subject, clash_meta_import_url, issue_token, load_publication_manifest,
                  mihomo_config, node_uri, parse_publication_manifest, proxy_password, public_node,
                  priority_nodes, shadowrocket_config, shadowrocket_import_url,
                  subscription_body, subscription_headers, v2box_config_import_url,
                  v2box_subscription_body, v2box_subscription_import_url, verify_token)


TEST_NODES = (
    Node("direct-la-anytls", "LA AnyTLS", Publication("anytls", "la.example", 24443, "la.example"),
         "us-la", "https://github.com/re8ch/service-backend/issues/1", "2026-12-03T00:00:00Z",
         "external-android", 200, "preferred", 10),
    Node("direct-la-hysteria2", "LA Hysteria2", Publication("hysteria2", "la.example", 24444, "la.example"),
         "us-la", "https://github.com/re8ch/service-backend/issues/1#issuecomment-2", "2026-12-03T00:00:00Z",
         "external-android", 200, "preferred", 20),
    Node("direct-cn-anytls", "CN AnyTLS", Publication("anytls", "cn.example", 24443, "cn.example"),
         "cn", "https://github.com/re8ch/service-backend/issues/1", "2026-12-03T00:00:00Z",
         "external-android", 150, "manual", 100),
)


class SubscriptionTests(unittest.TestCase):
    def setUp(self):
        self.secret = b"x" * 32

    def test_token_round_trip_and_expiry(self):
        token = issue_token(self.secret, "hliu74", "iphone", now=100)
        self.assertEqual(verify_token(self.secret, token, now=101)["device"], "iphone")
        with self.assertRaises(ValueError):
            verify_token(self.secret, token, now=100 + 91 * 86400)

    def test_tampered_token_is_rejected(self):
        token = issue_token(self.secret, "hliu74", "iphone", now=100)
        with self.assertRaises(ValueError):
            verify_token(self.secret, token + "x", now=101)

    def test_expired_token_is_accepted_only_inside_explicit_grace(self):
        token = issue_token(self.secret, "hliu74", "iphone", ttl_days=1, now=100)
        expired_at = 100 + 86400
        self.assertEqual(verify_token(self.secret, token, now=expired_at + 10,
                                      expiry_grace_seconds=30 * 86400)["device"], "iphone")
        with self.assertRaises(ValueError):
            verify_token(self.secret, token, now=expired_at + 30 * 86400,
                         expiry_grace_seconds=30 * 86400)

    def test_renewed_token_preserves_proxy_identity(self):
        original = issue_token(self.secret, "hliu74", "iphone", ttl_days=1, now=100)
        payload = verify_token(self.secret, original, now=101)
        renewed = issue_token(self.secret, payload["sub"], payload["device"], now=200,
                              token_id=payload["jti"])
        renewed_payload = verify_token(self.secret, renewed, now=201)
        self.assertEqual(renewed_payload["jti"], payload["jti"])
        self.assertEqual(proxy_password(self.secret, renewed_payload["jti"]),
                         proxy_password(self.secret, payload["jti"]))

    def test_subscription_uses_publication_not_runtime_target(self):
        raw = base64.b64decode(subscription_body("credential", TEST_NODES)).decode()
        self.assertEqual(len(raw.strip().splitlines()), 3)
        self.assertNotIn("anytls://credential@us-ca.access.re8ch.com:443", raw)
        self.assertIn("anytls://credential@la.example:24443", raw)
        self.assertNotIn("personal-access-us-ca", raw)
        self.assertNotIn("route-la.access.re8ch.com:4443", raw)
        self.assertIn("anytls://credential@cn.example:24443", raw)
        self.assertNotIn("direct-kl.access.re8ch.com:25443", raw)
        self.assertNotIn("anytls://credential@179.253.231.159:24443", raw)
        self.assertNotIn("anytls://credential@2.28.106.230:24443", raw)
        self.assertNotIn("direct-cn.access.re8ch.com:24444", raw)
        status = public_node(TEST_NODES[0])
        self.assertEqual(status["server"], "la.example")
        self.assertIsNone(status["healthy"])
        self.assertTrue(status["accepted"])
        self.assertEqual(status["publicationState"], "published")
        self.assertEqual(status["acceptanceEvidence"]["traffic"], "passed")
        self.assertNotIn("runtime", status)
        self.assertNotIn("service", status)

    def test_uri_uses_secure_tls(self):
        uri = node_uri(TEST_NODES[0], "credential")
        self.assertIn("insecure=0", uri)
        self.assertIn("sni=la.example", uri)

    def test_soft_quota_headers(self):
        headers = subscription_headers(12, 34, datetime(2026, 8, 26, tzinfo=timezone.utc))
        self.assertEqual(headers["Profile-Title"], "access re8ch com")
        self.assertEqual(headers["Cache-Control"], "no-store, no-cache, must-revalidate")
        self.assertEqual(headers["Pragma"], "no-cache")
        self.assertIn(f"total={MONTHLY_SOFT_LIMIT}", headers["Subscription-Userinfo"])
        self.assertIn("expire=1788220800", headers["Subscription-Userinfo"])

    def test_proxy_password_is_device_scoped(self):
        self.assertNotEqual(proxy_password(self.secret, "a"), proxy_password(self.secret, "b"))

    def test_identity_aliases_merge_github_and_local_login(self):
        aliases = {"hliu74@apple.com": "hliu74", "admin@re8ch.com": "hliu74", "woomou": "hliu74"}
        self.assertEqual(canonical_subject("woomou", "hliu74@apple.com", aliases), "hliu74")
        self.assertEqual(canonical_subject("local-subject", "admin@re8ch.com", aliases), "hliu74")

    def test_authorization_cache_and_fail_closed(self):
        cache = {"lastSuccess": 100, "members": {"hliu74": {"authorized": True, "admin": True}}}
        self.assertTrue(authorization(cache, "hliu74", now=101)["admin"])
        with self.assertRaises(PermissionError):
            authorization(cache, "other", now=101)
        with self.assertRaises(PermissionError):
            authorization(cache, "hliu74", now=100 + 86401)

    def test_mihomo_config_has_split_dns_and_mrs(self):
        config = mihomo_config("credential", "token", "https://sub.access.re8ch.com", TEST_NODES).decode()
        self.assertIn("enhanced-mode: fake-ip", config)
        self.assertIn("nameserver-policy:", config)
        self.assertIn("format: mrs", config)
        self.assertIn("RULE-SET,cn-ip,DIRECT,no-resolve", config)
        self.assertIn("DOMAIN-SUFFIX,cn,DIRECT", config)
        self.assertIn("DOMAIN-SUFFIX,cloud.tencent.com,DIRECT", config)
        self.assertIn("'+.cloud.tencent.com':", config)
        self.assertLess(config.index("DOMAIN-SUFFIX,cloud.tencent.com,DIRECT"), config.index("MATCH,PROXY"))
        self.assertIn("name: CODEX-STABLE", config)
        self.assertIn("  - name: AUTO\n    type: fallback", config)
        self.assertIn('      - LA-PREFERRED\n      - DIRECT', config)
        self.assertNotIn("德国 Falkenstein", config)

    def test_manifest_publishes_only_evidenced_entries(self):
        value = {"schemaVersion": 1, "version": "acceptance-1", "publications": [
            {"id": "ok", "name": "Accepted", "state": "published", "protocol": "anytls",
             "server": "ok.example", "port": 24443, "sni": "ok.example", "region": "us",
             "policyRole": "preferred", "priority": 10,
             "evidenceRef": "https://github.com/re8ch/service-backend/issues/1",
             "testedAt": "2026-12-03T00:00:00Z", "consumerClass": "external-android",
             "throughputMbps": 120,
             "acceptance": {"tlsSni": "passed", "authentication": "passed", "traffic": "passed"}},
            {"id": "hold", "name": "Withheld", "state": "withheld", "protocol": "anytls",
             "server": "hold.example", "port": 24443, "sni": "hold.example", "region": "us",
             "policyRole": "backup", "priority": 20},
        ]}
        manifest = parse_publication_manifest(value, now=datetime(2026, 12, 3, 1, tzinfo=timezone.utc))
        self.assertEqual(manifest.version, "acceptance-1")
        self.assertEqual([node.node_id for node in manifest.nodes], ["ok"])

    def test_manifest_rejects_missing_evidence_and_throughput_below_reviewed_floor(self):
        base = {"schemaVersion": 1, "version": "bad", "publications": [{
            "id": "bad", "name": "Bad", "state": "published", "protocol": "anytls",
            "server": "bad.example", "port": 24443, "sni": "bad.example", "region": "us",
            "policyRole": "preferred", "priority": 10}]}
        with self.assertRaises(PublicationUnavailable):
            parse_publication_manifest(base)
        base["publications"][0].update({
            "evidenceRef": "https://github.com/re8ch/service-backend/issues/1",
            "testedAt": "2026-12-03T00:00:00Z", "consumerClass": "external-android",
            "throughputMbps": 29,
            "acceptance": {"tlsSni": "passed", "authentication": "passed", "traffic": "passed"}})
        with self.assertRaises(PublicationUnavailable):
            parse_publication_manifest(base, now=datetime(2026, 12, 3, 1, tzinfo=timezone.utc))

    def test_manifest_rejects_future_or_unsafe_acceptance(self):
        entry = {"id": "safe", "name": "Safe", "state": "published", "protocol": "anytls",
                 "server": "safe.example", "port": 24443, "sni": "safe.example", "region": "us",
                 "policyRole": "preferred", "priority": 1,
                 "evidenceRef": "https://github.com/re8ch/service-backend/issues/1#issuecomment-2",
                 "testedAt": "2026-12-04T00:00:00Z", "consumerClass": "external-android",
                 "throughputMbps": 100,
                 "acceptance": {"tlsSni": "passed", "authentication": "passed", "traffic": "passed"}}
        value = {"schemaVersion": 1, "version": "v1", "publications": [entry]}
        with self.assertRaises(PublicationUnavailable):
            parse_publication_manifest(value, now=datetime(2026, 12, 3, tzinfo=timezone.utc))
        entry["testedAt"] = "2026-12-03T00:00:00Z"
        for field, invalid in (("name", "bad,name"), ("name", "bad\nname"),
                               ("server", "localhost"), ("server", "10.0.0.1"),
                               ("sni", "127.0.0.1"), ("evidenceRef", "issue://1"),
                               ("consumerClass", "local-macos")):
            candidate = {**entry, field: invalid}
            with self.assertRaises(PublicationUnavailable):
                parse_publication_manifest({**value, "publications": [candidate]},
                                           now=datetime(2026, 12, 3, 1, tzinfo=timezone.utc))
        incomplete = {**entry, "acceptance": {"tlsSni": "passed", "authentication": "passed",
                                               "traffic": "failed"}}
        with self.assertRaises(PublicationUnavailable):
            parse_publication_manifest({**value, "publications": [incomplete]},
                                       now=datetime(2026, 12, 3, 1, tzinfo=timezone.utc))

    def test_policy_groups_follow_role_then_priority(self):
        first = TEST_NODES[0]
        second = Node("second", "Second", Publication("anytls", "second.example", 443, "second.example"),
                      "us", first.evidence_ref, first.tested_at, first.consumer_class, 100, "preferred", 5)
        backup = Node("backup", "Backup", Publication("anytls", "backup.example", 443, "backup.example"),
                      "us", first.evidence_ref, first.tested_at, first.consumer_class, 100, "backup", 1)
        preferred, backups = priority_nodes((first, backup, second, TEST_NODES[2]))
        self.assertEqual([node.node_id for node in preferred], ["second", "direct-la-anytls"])
        self.assertEqual([node.node_id for node in backups], ["backup"])

    def test_manifest_file_is_strict_and_versioned(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manifest.json"
            path.write_text(json.dumps({"schemaVersion": 1, "version": "empty-1", "publications": []}))
            self.assertEqual(load_publication_manifest(path).version, "empty-1")
            path.write_text("not json")
            with self.assertRaises(PublicationUnavailable):
                load_publication_manifest(path)

    def test_renderers_fail_closed_without_accepted_publications(self):
        with self.assertRaises(PublicationUnavailable):
            subscription_body("credential", ())
        with self.assertRaises(PublicationUnavailable):
            mihomo_config("credential", "token", "https://sub.access.re8ch.com", ())
        with self.assertRaises(PublicationUnavailable):
            shadowrocket_config("credential", "token", "https://sub.access.re8ch.com", (), "empty-1")

    def test_manifest_without_preferred_policy_fails_closed(self):
        cn_only = (TEST_NODES[2],)
        with self.assertRaises(PublicationUnavailable):
            mihomo_config("credential", "token", "https://sub.access.re8ch.com", cn_only)
        with self.assertRaises(PublicationUnavailable):
            shadowrocket_config("credential", "token", "https://sub.access.re8ch.com", cn_only, "cn-1")

    def test_mihomo_forces_todesk_process_and_domains_direct(self):
        config = mihomo_config("credential", "token", "https://sub.access.re8ch.com", TEST_NODES).decode()
        self.assertIn("find-process-mode: strict", config)
        for process in ("ToDesk", "ToDesk_Service", "ToDesk_Session_Proxy"):
            self.assertIn(f"PROCESS-NAME,{process},DIRECT", config)
            self.assertLess(config.index(f"PROCESS-NAME,{process},DIRECT"), config.index("MATCH,PROXY"))
        self.assertIn("DOMAIN-SUFFIX,todesk.com,DIRECT", config)
        self.assertIn("'+.todesk.com':", config)

    def test_shadowrocket_config_defaults_to_proxy(self):
        config = shadowrocket_config("credential", "token", "https://sub.access.re8ch.com", TEST_NODES, "manifest-1").decode()
        self.assertIn("[Proxy]", config)
        self.assertNotIn("♻️ Auto · Smart Select = anytls, access.re8ch.com, 443", config)
        self.assertNotIn("🛟 Backup · Hysteria2", config)
        self.assertNotIn("♻️ RouteOS · Auto 决策 · AnyTLS", config)
        self.assertNotIn("🇺🇸 RouteOS · 洛杉矶 · Hysteria2", config)
        self.assertIn("LA AnyTLS = anytls, la.example, 24443", config)
        self.assertIn("LA Hysteria2 = hysteria2, la.example, 24444", config)
        self.assertIn("CN AnyTLS = anytls, cn.example, 24443", config)
        self.assertIn("[Proxy Group]", config)
        self.assertIn("PROXY = select, AUTO, CODEX-STABLE", config)
        self.assertIn("CODEX-STABLE = select, AUTO", config)
        self.assertIn("AUTO = fallback, LA-PREFERRED, DIRECT", config)
        self.assertIn("LA-PREFERRED = url-test, LA AnyTLS, LA Hysteria2", config)
        self.assertNotIn("179.253.231.159", config)
        self.assertNotIn("2.28.106.230", config)
        self.assertIn("🤖 AI = select, CODEX-STABLE, PROXY, AUTO, DIRECT", config)
        self.assertIn("update-url = https://sub.access.re8ch.com/s/token/shadowrocket.conf?v=manifest-1", config)
        self.assertIn("skip-proxy = 192.168.0.0/16", config)
        self.assertIn("dns-server = https://1.1.1.1/dns-query, https://dns.google/dns-query", config)
        self.assertIn("fallback-dns-server = https://dns.alidns.com/dns-query, https://doh.pub/dns-query", config)
        self.assertIn("DOMAIN,auth.openai.com,PROXY", config)
        self.assertIn("/current/ai.list,PROXY", config)
        self.assertIn("🍎 Apple = select, DIRECT, AUTO, PROXY", config)
        self.assertIn("🛡️ Ad Blocking = select, REJECT, DIRECT", config)
        self.assertIn("/current/direct-services.list,DIRECT", config)
        self.assertIn("/current/cn-ip.list,DIRECT,no-resolve", config)
        self.assertIn("DOMAIN-SUFFIX,cn,DIRECT", config)
        self.assertIn("DOMAIN-SUFFIX,cloud.tencent.com,DIRECT", config)
        self.assertIn("DOMAIN-SUFFIX,qcloud.com,DIRECT", config)
        self.assertLess(config.index("DOMAIN-SUFFIX,cloud.tencent.com,DIRECT"), config.index("FINAL,PROXY"))
        self.assertIn("FINAL,PROXY", config)
        self.assertIn("/current/cn.list,DIRECT", config)
        self.assertNotIn("personal-access-us-ca", config)

    def test_shadowrocket_forces_todesk_process_and_domains_direct(self):
        config = shadowrocket_config("credential", "token", "https://sub.access.re8ch.com", TEST_NODES, "manifest-1").decode()
        self.assertIn("todesk.com, *.todesk.com", config)
        for process in ("ToDesk", "ToDesk_Service", "ToDesk_Session_Proxy"):
            self.assertIn(f"PROCESS-NAME,{process},DIRECT", config)
            self.assertLess(config.index(f"PROCESS-NAME,{process},DIRECT"), config.index("FINAL,PROXY"))
        self.assertIn("DOMAIN-SUFFIX,todesk.com,DIRECT", config)

    def test_shadowrocket_import_url_encodes_complete_config_endpoint(self):
        url = shadowrocket_import_url("https://sub.access.re8ch.com/s/a.b/shadowrocket.conf")
        self.assertEqual(url, "shadowrocket://config/add/https%3A%2F%2Fsub.access.re8ch.com%2Fs%2Fa.b%2Fshadowrocket.conf")

    def test_v2box_import_urls_encode_subscription_and_single_config(self):
        subscription = v2box_subscription_import_url("https://sub.access.re8ch.com/s/a.b/v2box.txt")
        self.assertEqual(subscription, "v2box://install-sub?url=https%3A%2F%2Fsub.access.re8ch.com%2Fs%2Fa.b%2Fv2box.txt&name=access+re8ch+com")
        config = v2box_config_import_url("anytls://secret@example.com:443/?sni=example.com")
        self.assertEqual(config, "v2box://install-config?url=anytls%3A%2F%2Fsecret%40example.com%3A443%2F%3Fsni%3Dexample.com")

    def test_v2box_subscription_contains_only_verified_hysteria2_nodes(self):
        raw = base64.b64decode(v2box_subscription_body("credential", TEST_NODES)).decode()
        self.assertEqual(len(raw.strip().splitlines()), 1)
        self.assertNotIn("hysteria2://credential@direct-ca.access.re8ch.com:24444", raw)
        self.assertIn("hysteria2://credential@la.example:24444", raw)
        self.assertNotIn("hysteria2://credential@direct-kl.access.re8ch.com:24444", raw)
        self.assertNotIn("hysteria2://credential@direct-cn.access.re8ch.com:24444", raw)
        self.assertNotIn("anytls://", raw)
        self.assertNotIn("route-la.access.re8ch.com:4443", raw)

    def test_clash_meta_import_url_encodes_complete_config_endpoint(self):
        url = clash_meta_import_url("https://sub.access.re8ch.com/s/a.b/mihomo.yaml")
        self.assertEqual(url, "clash://install-config?url=https%3A%2F%2Fsub.access.re8ch.com%2Fs%2Fa.b%2Fmihomo.yaml")


if __name__ == "__main__":
    unittest.main()
