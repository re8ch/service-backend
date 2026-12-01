"""Pure helpers for the RE8CH personal access control plane."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from urllib.parse import quote, urlencode

MONTHLY_SOFT_LIMIT = 300 * 1024**3
AUTH_MAX_STALE_SECONDS = 24 * 60 * 60
PROFILE_TITLE = "access re8ch com"
SHADOWROCKET_PROFILE_REVISION = "20261202-transport-qualified-4"
SUBSCRIPTION_RENEWAL_GRACE_SECONDS = 30 * 86400

# Client subscriptions are reviewed desired state, not a projection of either
# Kubernetes cluster. Runtime observations may block a release, but must never
# add or remove endpoints from an already reviewed publication revision.
LOCKED_PUBLICATION_IDS = frozenset({
    "direct-la-anytls",
    "direct-la-hysteria2",
    "direct-la2-anytls",
    "direct-de-anytls",
    "direct-kl-anytls",
    "direct-cn-anytls",
})

# Publication intent and transport qualification are separate contracts.  The
# locked set is stable across cluster discovery, while this set is advanced
# only after an independent probe reaches the declared public listener.  A
# declared EndpointSlice or Ready control-plane object is not qualification.
TRANSPORT_QUALIFIED_PUBLICATION_IDS = frozenset({
    "direct-la-anytls",
    "direct-la-hysteria2",
    "direct-kl-anytls",
    "direct-cn-anytls",
})

# Keep critical mainland cloud consoles deterministic even when an upstream
# community ruleset is incomplete or temporarily unavailable.
CN_CLOUD_DIRECT_DOMAINS = (
    "cloud.tencent.com",
    "tencentcloud.com",
    "tencentcloudapi.com",
    "qcloud.com",
    "myqcloud.com",
    "qcloudcdn.com",
    "aliyun.com",
    "aliyuncs.com",
    "alicdn.com",
    "huaweicloud.com",
    "huaweicloudapis.com",
    "myhuaweicloud.com",
)

# Remote-control traffic must never inherit the cross-border exit. Process
# rules cover ToDesk's P2P sessions and dynamic UDP destinations; the domain
# rule also protects clients that only honor system-proxy bypasses.
REMOTE_CONTROL_DIRECT_DOMAINS = ("todesk.com",)
REMOTE_CONTROL_DIRECT_PROCESSES = ("ToDesk", "ToDesk_Service", "ToDesk_Session_Proxy")


@dataclass(frozen=True)
class Publication:
    protocol: str
    server: str
    port: int
    sni: str


@dataclass(frozen=True)
class RuntimeTarget:
    service: str
    listener: str
    region: str
    qualified_mbps: int
    healthy: bool = True


@dataclass(frozen=True)
class Node:
    node_id: str
    name: str
    publication: Publication
    runtime: RuntimeTarget

    @property
    def protocol(self) -> str:
        return self.publication.protocol

    @property
    def server(self) -> str:
        return self.publication.server

    @property
    def port(self) -> int:
        return self.publication.port


DEFAULT_NODES = (
    Node("auto", "♻️ Auto · Smart Select", Publication("anytls", "access.re8ch.com", 443, "access.re8ch.com"), RuntimeTarget("personal-access-auto", "access-anytls", "auto", 100)),
    Node("us-ca", "🇺🇸 US · California · AnyTLS", Publication("anytls", "us-ca.access.re8ch.com", 443, "us-ca.access.re8ch.com"), RuntimeTarget("personal-access-us-ca", "access-anytls", "us-ca", 100)),
    Node("backup", "🛟 Backup · Hysteria2", Publication("hysteria2", "backup.access.re8ch.com", 443, "backup.access.re8ch.com"), RuntimeTarget("personal-access-hysteria2", "access-hysteria2", "auto", 100, healthy=False)),
    # The first three entries above are immutable compatibility publications.
    # New topology-aware publications use distinct IDs and DNS names so an
    # existing Shadowrocket profile can refresh without losing a selected node.
    Node("route-auto-anytls", "♻️ RouteOS · Auto 决策 · AnyTLS", Publication("anytls", "access.re8ch.com", 443, "access.re8ch.com"), RuntimeTarget("personal-access-auto", "access-anytls", "routeos-auto", 100)),
    Node("route-auto-hysteria2", "♻️ RouteOS · Auto 决策 · Hysteria2", Publication("hysteria2", "backup.access.re8ch.com", 443, "backup.access.re8ch.com"), RuntimeTarget("personal-access-hysteria2", "access-hysteria2", "routeos-auto", 100, healthy=False)),
    Node("route-la-anytls", "🇺🇸 RouteOS · 洛杉矶 · AnyTLS", Publication("anytls", "route-la.access.re8ch.com", 443, "route-la.access.re8ch.com"), RuntimeTarget("personal-access-us-la", "access-anytls", "us-la", 100)),
    Node("route-la-hysteria2", "🇺🇸 RouteOS · 洛杉矶 · Hysteria2", Publication("hysteria2", "route-la.access.re8ch.com", 4443, "route-la.access.re8ch.com"), RuntimeTarget("personal-access-us-la", "access-hysteria2", "us-la", 100, healthy=False)),
    Node("route-kl-anytls", "🇲🇾 RouteOS · 吉隆坡 · AnyTLS", Publication("anytls", "my-kul.access.re8ch.com", 443, "my-kul.access.re8ch.com"), RuntimeTarget("personal-access-my-kul", "access-anytls", "my-kul", 100, healthy=False)),
    Node("route-kl-hysteria2", "🇲🇾 RouteOS · 吉隆坡 · Hysteria2", Publication("hysteria2", "route-kl.access.re8ch.com", 4444, "route-kl.access.re8ch.com"), RuntimeTarget("personal-access-my-kul", "access-hysteria2", "my-kul", 100, healthy=False)),
    Node("direct-la-anytls", "🇺🇸 Edge Direct · 洛杉矶 1 · AnyTLS", Publication("anytls", "direct-la.access.re8ch.com", 24443, "direct-la.access.re8ch.com"), RuntimeTarget("personal-access-us-la", "access-anytls", "us-la-direct", 100)),
    Node("direct-la-hysteria2", "🇺🇸 Edge Direct · 洛杉矶 1 · Hysteria2", Publication("hysteria2", "direct-la.access.re8ch.com", 24444, "direct-la.access.re8ch.com"), RuntimeTarget("personal-access-us-la", "access-hysteria2", "us-la-direct", 100)),
    Node("direct-la2-anytls", "🇺🇸 Edge Direct · 洛杉矶 2 · AnyTLS", Publication("anytls", "179.253.231.159", 24443, "access.re8ch.com"), RuntimeTarget("edge-access-anytls", "edge-access-anytls", "us-ca", 1000)),
    Node("direct-de-anytls", "🇩🇪 Edge Direct · 德国 Falkenstein · AnyTLS", Publication("anytls", "2.28.106.230", 24443, "access.re8ch.com"), RuntimeTarget("edge-access-anytls", "edge-access-anytls", "de-fsn", 400)),
    Node("direct-ca-hysteria2", "🇺🇸 Edge Direct · 洛杉矶 2 · Hysteria2", Publication("hysteria2", "direct-ca.access.re8ch.com", 24444, "direct-ca.access.re8ch.com"), RuntimeTarget("personal-access-us-ca", "access-hysteria2", "us-ca-direct", 100)),
    Node("direct-kl-anytls", "🇲🇾 Edge Direct · 吉隆坡 · AnyTLS", Publication("anytls", "direct-kl.access.re8ch.com", 24443, "direct-kl.access.re8ch.com"), RuntimeTarget("personal-access-my-kul", "access-anytls", "my-kul-direct", 100)),
    Node("direct-kl-hysteria2", "🇲🇾 Edge Direct · 吉隆坡 · Hysteria2", Publication("hysteria2", "direct-kl.access.re8ch.com", 24444, "direct-kl.access.re8ch.com"), RuntimeTarget("personal-access-my-kul", "access-hysteria2", "my-kul-direct", 100)),
    Node("direct-cn-anytls", "🇨🇳 Edge Direct · 娄底 · AnyTLS", Publication("anytls", "direct-cn.access.re8ch.com", 24443, "direct-cn.access.re8ch.com"), RuntimeTarget("personal-access-cn-loudi", "access-anytls", "cn-loudi-direct", 100)),
    Node("direct-cn-hysteria2", "🇨🇳 Edge Direct · 娄底 · Hysteria2", Publication("hysteria2", "direct-cn.access.re8ch.com", 24444, "direct-cn.access.re8ch.com"), RuntimeTarget("personal-access-cn-loudi", "access-hysteria2", "cn-loudi-direct", 100)),
    Node("relay-kl-cn-anytls", "🇲🇾→🇨🇳 吉隆坡中转 · 娄底出口 · AnyTLS", Publication("anytls", "direct-kl.access.re8ch.com", 25443, "direct-kl.access.re8ch.com"), RuntimeTarget("personal-access-my-kul", "access-anytls-loudi-relay", "my-kul-cn-loudi-relay", 100)),
)

SERVICE_RULESETS = (
    ("ai", "🤖 AI"), ("google", "🔎 Google / YouTube"), ("telegram", "✈️ Telegram"),
    ("streaming", "🎬 Streaming"), ("social", "💬 Social"), ("developer", "🧑‍💻 Developer"),
    ("cloud", "☁️ Cloud Storage"), ("speedtest", "📶 Speed Test"),
    ("apple", "🍎 Apple"), ("microsoft", "🪟 Microsoft"), ("games", "🎮 Games"),
)


def publication_enabled(node: Node) -> bool:
    return node.node_id in LOCKED_PUBLICATION_IDS


def publication_qualified(node: Node) -> bool:
    return (
        publication_enabled(node)
        and node.node_id in TRANSPORT_QUALIFIED_PUBLICATION_IDS
        and node.runtime.healthy
        and node.runtime.qualified_mbps >= 100
    )


def published_nodes(nodes: tuple[Node, ...] = DEFAULT_NODES) -> tuple[Node, ...]:
    published, endpoints = [], set()
    for node in nodes:
        if not publication_qualified(node):
            continue
        endpoint = (node.protocol, node.server, node.port)
        if endpoint in endpoints:
            continue
        endpoints.add(endpoint)
        published.append(node)
    return tuple(published)


def priority_nodes(active: tuple[Node, ...]) -> tuple[tuple[Node, ...], tuple[Node, ...]]:
    """Prefer both LA hosts, retaining Hysteria2 on the first host as a spare."""
    by_id = {node.node_id: node for node in active}
    # direct-la is the qualified overseas-la host until its new EdgeAccess
    # listener is enabled. Do not drop it when overseas-la-2 is discovered.
    la_one = by_id.get("edge-access-overseas-la") or by_id.get("direct-la-anytls")
    la_two = by_id.get("direct-la2-anytls") or by_id.get("edge-access-overseas-la-2")
    preferred = tuple(node for node in (
        la_one, la_two, by_id.get("direct-la-hysteria2")) if node)
    backup = tuple(node for node in active if node.node_id in {"direct-de-anytls", "edge-access-overseas-flk"})
    return preferred, backup


def public_node(node: Node) -> dict:
    # Runtime Service/listener names are control-plane details.  Status clients
    # receive only publication data plus non-sensitive qualification signals.
    enabled = publication_enabled(node)
    qualified = publication_qualified(node)
    return {
        "id": node.node_id,
        "name": node.name,
        **asdict(node.publication),
        "region": node.runtime.region,
        "healthy": qualified,
        "qualifiedMbps": node.runtime.qualified_mbps,
        "qualified": qualified,
    }


def canonical_subject(user: str | None, email: str | None, aliases: dict[str, str]) -> str:
    normalized_aliases = {str(key).strip().casefold(): str(value).strip() for key, value in aliases.items()}
    for candidate in (email, user):
        value = str(candidate or "").strip()
        if value and value.casefold() in normalized_aliases:
            return normalized_aliases[value.casefold()]
    subject = str(user or email or "").strip()
    if not subject:
        raise ValueError("Dex identity required")
    return subject.casefold()


def authorization(cache: dict, subject: str, now: int | None = None) -> dict:
    current = int(time.time() if now is None else now)
    last_success = int(cache.get("lastSuccess", 0) or 0)
    if not last_success or current - last_success > AUTH_MAX_STALE_SECONDS:
        raise PermissionError("authorization cache stale")
    member = cache.get("members", {}).get(subject)
    if not member or not member.get("authorized"):
        raise PermissionError("GitHub repository access required")
    return member


def b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def issue_token(secret: bytes, subject: str, device: str, ttl_days: int = 90, now: int | None = None,
                token_id: str | None = None) -> str:
    issued = int(now if now is not None else time.time())
    payload = {"sub": subject, "device": device, "iat": issued, "exp": issued + ttl_days * 86400,
               "jti": token_id or hashlib.sha256(f"{subject}\0{device}\0{issued}\0{secrets.token_hex(8)}".encode()).hexdigest()[:24]}
    body = b64url(json.dumps(payload, separators=(",", ":"), sort_keys=True).encode())
    signature = b64url(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    return f"{body}.{signature}"


def verify_token(secret: bytes, token: str, now: int | None = None,
                 expiry_grace_seconds: int = 0) -> dict:
    body, signature = token.split(".", 1)
    expected = b64url(hmac.new(secret, body.encode(), hashlib.sha256).digest())
    if not hmac.compare_digest(signature, expected):
        raise ValueError("invalid subscription token")
    payload = json.loads(b64url_decode(body))
    current = int(now if now is not None else time.time())
    if int(payload["exp"]) + expiry_grace_seconds <= current:
        raise ValueError("subscription token expired")
    return payload


def proxy_password(secret: bytes, token_id: str) -> str:
    return hmac.new(secret, f"proxy:{token_id}".encode(), hashlib.sha256).hexdigest()


def node_uri(node: Node, password: str) -> str:
    label = quote(node.name, safe="")
    query = urlencode({"sni": node.publication.sni, "insecure": "0"})
    if node.protocol == "anytls":
        return f"anytls://{password}@{node.server}:{node.port}/?{query}#{label}"
    if node.protocol == "hysteria2":
        return f"hysteria2://{password}@{node.server}:{node.port}/?{query}#{label}"
    raise ValueError(f"unsupported protocol: {node.protocol}")


def subscription_body(password: str, nodes: tuple[Node, ...] = DEFAULT_NODES) -> bytes:
    raw = "\n".join(node_uri(node, password) for node in published_nodes(nodes)) + "\n"
    return base64.b64encode(raw.encode())


def v2box_subscription_body(password: str, nodes: tuple[Node, ...] = DEFAULT_NODES) -> bytes:
    """Return only protocols V2Box can import from this service."""
    compatible = tuple(node for node in published_nodes(nodes) if node.protocol == "hysteria2")
    raw = "\n".join(node_uri(node, password) for node in compatible) + "\n"
    return base64.b64encode(raw.encode())


def mihomo_proxy(node: Node, password: str) -> list[str]:
    p = node.publication
    credential_field = "password"
    return [f"  - name: {json.dumps(node.name, ensure_ascii=False)}", f"    type: {p.protocol}",
            f"    server: {p.server}", f"    port: {p.port}", f"    {credential_field}: {json.dumps(password)}",
            f"    sni: {p.sni}", "    skip-cert-verify: false", "    udp: true"]


def mihomo_config(password: str, token: str, base_url: str, nodes: tuple[Node, ...] = DEFAULT_NODES) -> bytes:
    active = published_nodes(nodes)
    names = [json.dumps(node.name, ensure_ascii=False) for node in active]
    preferred, backup = priority_nodes(active)
    preferred_names = [json.dumps(node.name, ensure_ascii=False) for node in preferred]
    backup_names = [json.dumps(node.name, ensure_ascii=False) for node in backup]
    out = ["mixed-port: 7890", "allow-lan: false", "mode: rule", "log-level: warning", "ipv6: false",
           "find-process-mode: strict", "unified-delay: true", "tcp-concurrent: true", "proxies:"]
    for node in active:
        out.extend(mihomo_proxy(node, password))
    out.extend(["proxy-groups:", "  - name: PROXY", "    type: select", "    proxies:", "      - AUTO", "      - CODEX-STABLE"])
    out.extend(f"      - {name}" for name in names)
    out.extend(["      - DIRECT", "  - name: CODEX-STABLE", "    type: select", "    proxies:", "      - AUTO",
                "  - name: AUTO", "    type: fallback", "    url: https://www.gstatic.com/generate_204",
                "    interval: 600", "    proxies:", "      - LA-PREFERRED"])
    out.extend(f"      - {name}" for name in backup_names)
    out.extend(["      - DIRECT", "  - name: LA-PREFERRED", "    type: url-test", "    url: https://www.gstatic.com/generate_204",
                "    interval: 600", "    tolerance: 80", "    proxies:"])
    out.extend(f"      - {name}" for name in preferred_names)
    for _rule_id, label in SERVICE_RULESETS:
        if _rule_id == "ai":
            choices = ("CODEX-STABLE", "PROXY", "AUTO", "DIRECT")
        else:
            choices = ("DIRECT", "AUTO", "PROXY") if _rule_id in {"apple", "microsoft", "speedtest"} else ("PROXY", "AUTO", "DIRECT")
        out.extend([f"  - name: {label}", "    type: select", "    proxies:"])
        out.extend(f"      - {choice}" for choice in choices)
    rule_names = ("private", "cn", "geolocation-!cn", "cn-ip", "private-ip", "openai", "anthropic", "google",
                  "youtube", "telegram", "netflix", "disney", "hbo", "spotify", "tiktok", "twitter",
                  "github", "gitlab", "apple", "microsoft", "steam", "category-games")
    out.append("rule-providers:")
    for name in rule_names:
        behavior = "ipcidr" if name.endswith("-ip") else "domain"
        out.extend([f"  {name}:", "    type: http", f"    behavior: {behavior}", "    format: mrs",
                    f"    url: {base_url}/r/{token}/current/{name}.mrs", f"    path: ./rules/{name}.mrs", "    interval: 86400"])
    out.extend(["dns:", "  enable: true", "  ipv6: false", "  enhanced-mode: fake-ip", "  fake-ip-range: 198.18.0.1/16",
                "  default-nameserver:", "    - 223.5.5.5", "    - 119.29.29.29",
                "  proxy-server-nameserver:", "    - https://dns.alidns.com/dns-query", "    - https://doh.pub/dns-query",
                "  direct-nameserver:", "    - https://dns.alidns.com/dns-query", "    - https://doh.pub/dns-query",
                "  nameserver:", "    - https://1.1.1.1/dns-query#PROXY", "    - https://dns.google/dns-query#PROXY",
                "  nameserver-policy:",
                *[line for domain in REMOTE_CONTROL_DIRECT_DOMAINS for line in
                  (f"    '+.{domain}':", "      - https://dns.alidns.com/dns-query", "      - https://doh.pub/dns-query")],
                *[line for domain in CN_CLOUD_DIRECT_DOMAINS for line in
                  (f"    '+.{domain}':", "      - https://dns.alidns.com/dns-query", "      - https://doh.pub/dns-query")],
                "    'rule-set:private,cn,apple,microsoft':", "      - https://dns.alidns.com/dns-query", "      - https://doh.pub/dns-query",
                "rules:",
                *[f"  - PROCESS-NAME,{process},DIRECT" for process in REMOTE_CONTROL_DIRECT_PROCESSES],
                *[f"  - DOMAIN-SUFFIX,{domain},DIRECT" for domain in REMOTE_CONTROL_DIRECT_DOMAINS],
                "  - RULE-SET,private,DIRECT", "  - RULE-SET,private-ip,DIRECT,no-resolve",
                *[f"  - DOMAIN-SUFFIX,{domain},DIRECT" for domain in CN_CLOUD_DIRECT_DOMAINS],
                "  - RULE-SET,apple,🍎 Apple", "  - RULE-SET,microsoft,🪟 Microsoft", "  - RULE-SET,openai,PROXY",
                "  - RULE-SET,anthropic,PROXY", "  - RULE-SET,google,🔎 Google / YouTube", "  - RULE-SET,youtube,🔎 Google / YouTube",
                "  - RULE-SET,telegram,✈️ Telegram", "  - RULE-SET,netflix,🎬 Streaming", "  - RULE-SET,disney,🎬 Streaming",
                "  - RULE-SET,hbo,🎬 Streaming", "  - RULE-SET,spotify,🎬 Streaming", "  - RULE-SET,tiktok,💬 Social",
                "  - RULE-SET,twitter,💬 Social", "  - RULE-SET,github,🧑‍💻 Developer", "  - RULE-SET,gitlab,🧑‍💻 Developer",
                "  - RULE-SET,steam,🎮 Games", "  - RULE-SET,category-games,🎮 Games", "  - DOMAIN-SUFFIX,cn,DIRECT", "  - RULE-SET,cn,DIRECT", "  - RULE-SET,cn-ip,DIRECT,no-resolve",
                "  - RULE-SET,geolocation-!cn,PROXY", "  - MATCH,PROXY", ""])
    return "\n".join(out).encode()


def shadowrocket_proxy(node: Node, password: str) -> str:
    publication = node.publication
    common = f"{node.name} = {publication.protocol}, {publication.server}, {publication.port}"
    if publication.protocol == "anytls":
        return f"{common}, password={password}, peer={publication.sni}, udp=1"
    if publication.protocol == "hysteria2":
        return f"{common}, auth={password}, peer={publication.sni}, udp=1"
    raise ValueError(f"unsupported Shadowrocket protocol: {publication.protocol}")


def shadowrocket_config(password: str, token: str, base_url: str,
                        nodes: tuple[Node, ...] = DEFAULT_NODES) -> bytes:
    active = published_nodes(nodes)
    names = [node.name for node in active]
    preferred, backup = priority_nodes(active)
    preferred_names = [node.name for node in preferred]
    backup_names = [node.name for node in backup]
    config_url = f"{base_url}/s/{token}/shadowrocket.conf?v={SHADOWROCKET_PROFILE_REVISION}"
    lines = ["[General]", "bypass-system = true", "ipv6 = false", "prefer-ipv6 = false",
             "skip-proxy = 192.168.0.0/16, 10.0.0.0/8, 172.16.0.0/12, 127.0.0.0/8, localhost, *.local, todesk.com, *.todesk.com",
             "tun-excluded-routes = 10.0.0.0/8, 100.64.0.0/10, 127.0.0.0/8, 169.254.0.0/16, 172.16.0.0/12, 192.168.0.0/16, 224.0.0.0/4",
             "dns-server = https://1.1.1.1/dns-query, https://dns.google/dns-query",
             "fallback-dns-server = https://dns.alidns.com/dns-query, https://doh.pub/dns-query",
             "dns-direct-system = false", "dns-fallback-system = false",
             "icmp-auto-reply = true", "private-ip-answer = false",
             f"update-url = {config_url}",
             "udp-policy-not-supported-behaviour = REJECT", "", "[Proxy]"]
    lines.extend(shadowrocket_proxy(node, password) for node in active)
    lines.extend(["", "[Proxy Group]",
                  f"PROXY = select, AUTO, CODEX-STABLE, {', '.join(names)}, DIRECT",
                  "CODEX-STABLE = select, AUTO",
                  f"AUTO = fallback, LA-PREFERRED, {', '.join(backup_names + ['DIRECT'])}, interval=600, timeout=5, url=https://www.gstatic.com/generate_204",
                  f"LA-PREFERRED = url-test, {', '.join(preferred_names)}, interval=600, tolerance=80, timeout=5, url=https://www.gstatic.com/generate_204"])
    for _rule_id, label in SERVICE_RULESETS:
        if _rule_id == "ai":
            choices = "CODEX-STABLE, PROXY, AUTO, DIRECT"
        else:
            choices = "DIRECT, AUTO, PROXY" if _rule_id in {"apple", "microsoft", "speedtest"} else "PROXY, AUTO, DIRECT"
        lines.append(f"{label} = select, {choices}")
    lines.append("🛡️ Ad Blocking = select, REJECT, DIRECT")
    mapping = (("private", "DIRECT", ""), ("adblock", "🛡️ Ad Blocking", ""),
               ("direct-services", "DIRECT", ""), ("apple", "🍎 Apple", ""),
               ("microsoft", "🪟 Microsoft", ""), ("ai", "PROXY", ""),
               ("google", "🔎 Google / YouTube", ""), ("telegram", "✈️ Telegram", ""),
               ("streaming", "🎬 Streaming", ""), ("social", "💬 Social", ""),
               ("developer", "🧑‍💻 Developer", ""), ("cloud", "☁️ Cloud Storage", ""),
               ("speedtest", "📶 Speed Test", ""), ("games", "🎮 Games", ""),
               ("cn", "DIRECT", ""), ("cn-ip", "DIRECT", ",no-resolve"))
    lines.extend(["", "[Rule]"])
    lines.extend(f"PROCESS-NAME,{process},DIRECT" for process in REMOTE_CONTROL_DIRECT_PROCESSES)
    lines.extend(f"DOMAIN-SUFFIX,{domain},DIRECT" for domain in REMOTE_CONTROL_DIRECT_DOMAINS)
    # AI traffic follows the main PROXY selection. Selecting Loudi must not be
    # bypassed by a separately persisted AI policy group.
    lines.extend(["DOMAIN,auth.openai.com,PROXY", "DOMAIN-SUFFIX,openai.com,PROXY", "DOMAIN-SUFFIX,chatgpt.com,PROXY"])
    lines.extend(f"DOMAIN-SUFFIX,{domain},DIRECT" for domain in CN_CLOUD_DIRECT_DOMAINS)
    for rule_id, policy, option in mapping:
        lines.append(f"RULE-SET,{base_url}/r/{token}/current/{rule_id}.list,{policy}{option}")
    lines.extend(["DOMAIN-SUFFIX,cn,DIRECT", "GEOIP,CN,DIRECT,no-resolve", "FINAL,PROXY", ""])
    return "\n".join(lines).encode()


def shadowrocket_import_url(config_url: str) -> str:
    # Shadowrocket's config installer takes the percent-encoded remote URL as
    # the path payload. The query form may open the app without adding a file.
    return "shadowrocket://config/add/" + quote(config_url, safe="")


def v2box_subscription_import_url(subscription_url: str, name: str = PROFILE_TITLE) -> str:
    return "v2box://install-sub?" + urlencode({"url": subscription_url, "name": name})


def v2box_config_import_url(config_url: str) -> str:
    return "v2box://install-config?" + urlencode({"url": config_url})


def clash_meta_import_url(config_url: str) -> str:
    """Build the URL scheme understood by ClashX and Clash Meta clients."""
    return "clash://install-config?url=" + quote(config_url, safe="")


def month_end_epoch(now: datetime | None = None) -> int:
    current = now or datetime.now(timezone.utc)
    boundary = datetime(current.year + (current.month == 12), 1 if current.month == 12 else current.month + 1, 1, tzinfo=timezone.utc)
    return int(boundary.timestamp())


def subscription_headers(upload: int = 0, download: int = 0, now: datetime | None = None) -> dict[str, str]:
    return {"Subscription-Userinfo": f"upload={max(0, upload)}; download={max(0, download)}; total={MONTHLY_SOFT_LIMIT}; expire={month_end_epoch(now)}",
            "Profile-Title": PROFILE_TITLE, "Profile-Update-Interval": "6",
            "Cache-Control": "no-store, no-cache, must-revalidate", "Pragma": "no-cache", "Expires": "0"}
