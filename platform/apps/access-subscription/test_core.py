import base64
import unittest
from datetime import datetime, timezone

from core import (DEFAULT_NODES, MONTHLY_SOFT_LIMIT, TRANSPORT_QUALIFIED_PUBLICATION_IDS, Node, Publication, RuntimeTarget, authorization, canonical_subject, clash_meta_import_url, issue_token, mihomo_config,
                  node_uri, proxy_password, public_node, shadowrocket_config, shadowrocket_import_url,
                  subscription_body, subscription_headers, v2box_config_import_url,
                  v2box_subscription_body, v2box_subscription_import_url, verify_token)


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
        raw = base64.b64decode(subscription_body("credential")).decode()
        self.assertEqual(len(raw.strip().splitlines()), 4)
        self.assertNotIn("anytls://credential@us-ca.access.re8ch.com:443", raw)
        self.assertIn("anytls://credential@direct-la.access.re8ch.com:24443", raw)
        self.assertNotIn("personal-access-us-ca", raw)
        self.assertNotIn("route-la.access.re8ch.com:4443", raw)
        self.assertIn("direct-la.access.re8ch.com:24443", raw)
        self.assertIn("anytls://credential@direct-cn.access.re8ch.com:24443", raw)
        self.assertIn("anytls://credential@direct-kl.access.re8ch.com:24443", raw)
        self.assertNotIn("direct-kl.access.re8ch.com:25443", raw)
        self.assertNotIn("anytls://credential@179.253.231.159:24443", raw)
        self.assertNotIn("anytls://credential@2.28.106.230:24443", raw)
        self.assertNotIn("direct-cn.access.re8ch.com:24444", raw)
        status = public_node(DEFAULT_NODES[1])
        self.assertEqual(status["server"], "us-ca.access.re8ch.com")
        self.assertFalse(status["healthy"])
        self.assertFalse(status["qualified"])
        self.assertNotIn("runtime", status)
        self.assertNotIn("service", status)

    def test_uri_uses_secure_tls(self):
        uri = node_uri(DEFAULT_NODES[0], "credential")
        self.assertIn("insecure=0", uri)
        self.assertIn("sni=access.re8ch.com", uri)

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
        config = mihomo_config("credential", "token", "https://sub.access.re8ch.com").decode()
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

    def test_unreviewed_runtime_nodes_cannot_change_locked_groups(self):
        dynamic = (
            Node("edge-access-overseas-la", "LA 1", Publication("anytls", "179.255.126.104", 24443, "access.re8ch.com"), RuntimeTarget("edge-access-anytls", "edge-access-anytls", "us-ca", 1000)),
            Node("edge-access-overseas-la-2", "LA 2", Publication("anytls", "179.253.231.159", 24443, "access.re8ch.com"), RuntimeTarget("edge-access-anytls", "edge-access-anytls", "us-ca", 1000)),
            Node("edge-access-overseas-flk", "DE", Publication("anytls", "2.28.106.230", 24443, "access.re8ch.com"), RuntimeTarget("edge-access-anytls", "edge-access-anytls", "de-fsn", 400)),
        )
        mihomo = mihomo_config("credential", "token", "https://sub.access.re8ch.com", DEFAULT_NODES + dynamic).decode()
        self.assertIn('  - name: AUTO\n    type: fallback\n    url: https://www.gstatic.com/generate_204\n    interval: 600\n    proxies:\n      - LA-PREFERRED\n      - DIRECT', mihomo)
        self.assertNotIn('name: "LA 1"', mihomo)
        self.assertIn('  - name: LA-PREFERRED\n    type: url-test\n    url: https://www.gstatic.com/generate_204\n    interval: 600\n    tolerance: 80\n    proxies:\n      - "🇺🇸 Edge Direct · 洛杉矶 1 · AnyTLS"\n      - "🇺🇸 Edge Direct · 洛杉矶 1 · Hysteria2"', mihomo)
        self.assertNotIn("179.253.231.159", mihomo)
        self.assertNotIn("2.28.106.230", mihomo)
        shadowrocket = shadowrocket_config("credential", "token", "https://sub.access.re8ch.com", DEFAULT_NODES + dynamic).decode()
        self.assertIn("AUTO = fallback, LA-PREFERRED, DIRECT", shadowrocket)
        self.assertNotIn("LA 1 = anytls", shadowrocket)
        self.assertIn("LA-PREFERRED = url-test, 🇺🇸 Edge Direct · 洛杉矶 1 · AnyTLS, 🇺🇸 Edge Direct · 洛杉矶 1 · Hysteria2", shadowrocket)
        self.assertNotIn("179.253.231.159", shadowrocket)
        self.assertNotIn("2.28.106.230", shadowrocket)

    def test_unqualified_discovery_cannot_republish_withdrawn_endpoints(self):
        dynamic = (
            Node("edge-access-overseas-la-2", "LA 2", Publication("anytls", "179.253.231.159", 24443, "access.re8ch.com"), RuntimeTarget("edge-access-anytls", "edge-access-anytls", "us-ca", 1000)),
            Node("edge-access-overseas-flk", "DE", Publication("anytls", "2.28.106.230", 24443, "access.re8ch.com"), RuntimeTarget("edge-access-anytls", "edge-access-anytls", "de-fsn", 400)),
        )
        shadowrocket = shadowrocket_config("credential", "token", "https://sub.access.re8ch.com", DEFAULT_NODES + dynamic).decode()
        self.assertIn("LA-PREFERRED = url-test, 🇺🇸 Edge Direct · 洛杉矶 1 · AnyTLS, 🇺🇸 Edge Direct · 洛杉矶 1 · Hysteria2", shadowrocket)
        self.assertIn("AUTO = fallback, LA-PREFERRED, DIRECT", shadowrocket)
        self.assertNotIn("179.253.231.159", shadowrocket)
        self.assertNotIn("2.28.106.230", shadowrocket)
        mihomo = mihomo_config("credential", "token", "https://sub.access.re8ch.com", DEFAULT_NODES + dynamic).decode()
        self.assertIn('      - "🇺🇸 Edge Direct · 洛杉矶 1 · AnyTLS"\n      - "🇺🇸 Edge Direct · 洛杉矶 1 · Hysteria2"', mihomo)

    def test_transport_qualification_is_separate_from_locked_intent(self):
        self.assertEqual(TRANSPORT_QUALIFIED_PUBLICATION_IDS, {
            "direct-la-anytls", "direct-la-hysteria2", "direct-kl-anytls", "direct-cn-anytls",
        })

    def test_mihomo_forces_todesk_process_and_domains_direct(self):
        config = mihomo_config("credential", "token", "https://sub.access.re8ch.com").decode()
        self.assertIn("find-process-mode: strict", config)
        for process in ("ToDesk", "ToDesk_Service", "ToDesk_Session_Proxy"):
            self.assertIn(f"PROCESS-NAME,{process},DIRECT", config)
            self.assertLess(config.index(f"PROCESS-NAME,{process},DIRECT"), config.index("MATCH,PROXY"))
        self.assertIn("DOMAIN-SUFFIX,todesk.com,DIRECT", config)
        self.assertIn("'+.todesk.com':", config)

    def test_shadowrocket_config_defaults_to_proxy(self):
        config = shadowrocket_config("credential", "token", "https://sub.access.re8ch.com").decode()
        self.assertIn("[Proxy]", config)
        self.assertNotIn("♻️ Auto · Smart Select = anytls, access.re8ch.com, 443", config)
        self.assertNotIn("🛟 Backup · Hysteria2", config)
        self.assertNotIn("♻️ RouteOS · Auto 决策 · AnyTLS", config)
        self.assertNotIn("🇺🇸 RouteOS · 洛杉矶 · Hysteria2", config)
        self.assertIn("🇲🇾 Edge Direct · 吉隆坡 · AnyTLS = anytls, direct-kl.access.re8ch.com, 24443", config)
        self.assertNotIn("direct-kl.access.re8ch.com, 25443", config)
        self.assertIn("🇺🇸 Edge Direct · 洛杉矶 1 · AnyTLS = anytls, direct-la.access.re8ch.com, 24443", config)
        self.assertIn("🇺🇸 Edge Direct · 洛杉矶 1 · Hysteria2 = hysteria2, direct-la.access.re8ch.com, 24444", config)
        self.assertIn("🇨🇳 Edge Direct · 娄底 · AnyTLS = anytls, direct-cn.access.re8ch.com, 24443", config)
        self.assertIn("[Proxy Group]", config)
        self.assertIn("PROXY = select, AUTO, CODEX-STABLE", config)
        self.assertIn("CODEX-STABLE = select, AUTO", config)
        self.assertIn("AUTO = fallback, LA-PREFERRED, DIRECT", config)
        self.assertIn("LA-PREFERRED = url-test, 🇺🇸 Edge Direct · 洛杉矶 1 · AnyTLS, 🇺🇸 Edge Direct · 洛杉矶 1 · Hysteria2", config)
        self.assertNotIn("179.253.231.159", config)
        self.assertNotIn("2.28.106.230", config)
        self.assertIn("🇨🇳 Edge Direct · 娄底 · AnyTLS = anytls, direct-cn.access.re8ch.com, 24443", config)
        self.assertIn("🤖 AI = select, CODEX-STABLE, PROXY, AUTO, DIRECT", config)
        self.assertIn("update-url = https://sub.access.re8ch.com/s/token/shadowrocket.conf?v=20261202-transport-qualified-4", config)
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
        config = shadowrocket_config("credential", "token", "https://sub.access.re8ch.com").decode()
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
        raw = base64.b64decode(v2box_subscription_body("credential")).decode()
        self.assertEqual(len(raw.strip().splitlines()), 1)
        self.assertNotIn("hysteria2://credential@direct-ca.access.re8ch.com:24444", raw)
        self.assertIn("hysteria2://credential@direct-la.access.re8ch.com:24444", raw)
        self.assertNotIn("hysteria2://credential@direct-kl.access.re8ch.com:24444", raw)
        self.assertNotIn("hysteria2://credential@direct-cn.access.re8ch.com:24444", raw)
        self.assertNotIn("anytls://", raw)
        self.assertNotIn("route-la.access.re8ch.com:4443", raw)

    def test_clash_meta_import_url_encodes_complete_config_endpoint(self):
        url = clash_meta_import_url("https://sub.access.re8ch.com/s/a.b/mihomo.yaml")
        self.assertEqual(url, "clash://install-config?url=https%3A%2F%2Fsub.access.re8ch.com%2Fs%2Fa.b%2Fmihomo.yaml")


if __name__ == "__main__":
    unittest.main()
