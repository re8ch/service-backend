"""Pure helpers for the RE8CH personal access control plane."""

from __future__ import annotations

import base64
import hashlib
import hmac
import ipaddress
import json
import re
import secrets
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote, urlencode

MONTHLY_SOFT_LIMIT = 300 * 1024**3
AUTH_MAX_STALE_SECONDS = 24 * 60 * 60
PROFILE_TITLE = "access re8ch com"
SUBSCRIPTION_RENEWAL_GRACE_SECONDS = 30 * 86400
PUBLICATION_SCHEMA_VERSION = 1
MIN_PUBLICATION_THROUGHPUT_MBPS = 30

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
class Node:
    node_id: str
    name: str
    publication: Publication
    region: str
    evidence_ref: str
    tested_at: str
    consumer_class: str
    qualified_mbps: int
    policy_role: str
    priority: int

    @property
    def protocol(self) -> str:
        return self.publication.protocol

    @property
    def server(self) -> str:
        return self.publication.server

    @property
    def port(self) -> int:
        return self.publication.port


@dataclass(frozen=True)
class PublicationManifest:
    version: str
    nodes: tuple[Node, ...]


class PublicationUnavailable(RuntimeError):
    pass


ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
HOST_PATTERN = re.compile(r"^(?=.{1,253}\.?$)(?:[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?\.)+[a-zA-Z]{2,63}\.?$")
EVIDENCE_PATTERN = re.compile(
    r"^https://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+/issues/[1-9][0-9]*(?:#issuecomment-[1-9][0-9]*)?$"
)
CONSUMER_CLASSES = frozenset({"external-android", "external-ios", "external-linux", "external-windows"})
POLICY_ROLES = frozenset({"preferred", "backup", "manual"})


def _safe_text(value: object, maximum: int, *, allow_comma: bool = True) -> bool:
    return (isinstance(value, str) and 0 < len(value) <= maximum and value == value.strip()
            and not any(ord(char) < 32 or ord(char) == 127 for char in value)
            and (allow_comma or "," not in value))


def _safe_name(value: object) -> bool:
    return _safe_text(value, 80, allow_comma=False) and not any(char in "=[]" for char in value)


def _public_server(value: object) -> bool:
    if not _safe_text(value, 253):
        return False
    try:
        return ipaddress.ip_address(value).is_global
    except ValueError:
        return bool(HOST_PATTERN.fullmatch(value))


def _tls_name(value: object) -> bool:
    return _safe_text(value, 253) and bool(HOST_PATTERN.fullmatch(value))


def parse_publication_manifest(value: object, now: datetime | None = None) -> PublicationManifest:
    if not isinstance(value, dict) or set(value) != {"schemaVersion", "version", "publications"}:
        raise PublicationUnavailable("publication manifest invalid")
    if (not isinstance(value["schemaVersion"], int) or isinstance(value["schemaVersion"], bool)
            or value["schemaVersion"] != PUBLICATION_SCHEMA_VERSION):
        raise PublicationUnavailable("publication manifest schema unsupported")
    version = value["version"]
    entries = value["publications"]
    if not _safe_text(version, 64, allow_comma=False) or not isinstance(entries, list):
        raise PublicationUnavailable("publication manifest invalid")
    nodes, ids, endpoints = [], set(), set()
    required = {"id", "name", "state", "protocol", "server", "port", "sni", "region",
                "policyRole", "priority"}
    evidence = {"evidenceRef", "testedAt", "consumerClass", "throughputMbps", "acceptance"}
    for entry in entries:
        if not isinstance(entry, dict) or not required.issubset(entry) or set(entry) - required - evidence:
            raise PublicationUnavailable("publication entry invalid")
        if not isinstance(entry["state"], str) or entry["state"] not in {"published", "withheld"}:
            raise PublicationUnavailable("publication state invalid")
        node_id = entry["id"]
        protocol = entry["protocol"]
        port = entry["port"]
        if (not _safe_text(node_id, 63) or not ID_PATTERN.fullmatch(node_id)
                or not _safe_name(entry["name"])
                or not _public_server(entry["server"]) or not _tls_name(entry["sni"])
                or not _safe_text(entry["region"], 63) or not ID_PATTERN.fullmatch(entry["region"])):
            raise PublicationUnavailable("publication entry invalid")
        if (node_id in ids or not isinstance(protocol, str) or protocol not in {"anytls", "hysteria2"}
                or not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535):
            raise PublicationUnavailable("publication entry invalid")
        ids.add(node_id)
        role, priority = entry["policyRole"], entry["priority"]
        if (not isinstance(role, str) or role not in POLICY_ROLES or not isinstance(priority, int)
                or isinstance(priority, bool) or not 0 <= priority <= 1000):
            raise PublicationUnavailable("publication policy invalid")
        if entry["state"] == "withheld":
            continue
        if not evidence.issubset(entry):
            raise PublicationUnavailable("published entry lacks acceptance evidence")
        evidence_strings = (entry["evidenceRef"], entry["testedAt"], entry["consumerClass"])
        throughput = entry["throughputMbps"]
        if not all(isinstance(item, str) and item.strip() for item in evidence_strings):
            raise PublicationUnavailable("published entry lacks acceptance evidence")
        if (not EVIDENCE_PATTERN.fullmatch(entry["evidenceRef"])
                or not isinstance(entry["consumerClass"], str)
                or entry["consumerClass"] not in CONSUMER_CLASSES):
            raise PublicationUnavailable("published entry has invalid acceptance evidence")
        acceptance = entry["acceptance"]
        if (not isinstance(acceptance, dict)
                or set(acceptance) != {"tlsSni", "authentication", "traffic"}
                or any(acceptance[field] != "passed" for field in acceptance)):
            raise PublicationUnavailable("published entry has incomplete acceptance")
        try:
            tested_at = datetime.fromisoformat(entry["testedAt"].replace("Z", "+00:00"))
        except ValueError as exc:
            raise PublicationUnavailable("published entry has invalid acceptance time") from exc
        if tested_at.tzinfo is None:
            raise PublicationUnavailable("published entry has invalid acceptance time")
        current = now or datetime.now(timezone.utc)
        if tested_at > current.astimezone(tested_at.tzinfo):
            raise PublicationUnavailable("published entry acceptance time is in the future")
        if (not isinstance(throughput, int) or isinstance(throughput, bool)
                or throughput < MIN_PUBLICATION_THROUGHPUT_MBPS):
            raise PublicationUnavailable("published entry fails throughput gate")
        endpoint = (protocol, entry["server"], port)
        if endpoint in endpoints:
            raise PublicationUnavailable("published endpoint duplicated")
        endpoints.add(endpoint)
        nodes.append(Node(node_id, entry["name"], Publication(protocol, entry["server"], port, entry["sni"]),
                          entry["region"], entry["evidenceRef"], entry["testedAt"],
                          entry["consumerClass"], throughput, role, priority))
    if nodes and not any(node.policy_role == "preferred" for node in nodes):
        raise PublicationUnavailable("published manifest lacks a preferred node")
    return PublicationManifest(version.strip(), tuple(nodes))


def load_publication_manifest(path: str | Path) -> PublicationManifest:
    try:
        return parse_publication_manifest(json.loads(Path(path).read_text()))
    except (OSError, ValueError) as exc:
        raise PublicationUnavailable("publication manifest unavailable") from exc


def require_published_nodes(nodes: tuple[Node, ...]) -> tuple[Node, ...]:
    if not nodes:
        raise PublicationUnavailable("no accepted publications")
    return nodes

SERVICE_RULESETS = (
    ("ai", "🤖 AI"), ("google", "🔎 Google / YouTube"), ("telegram", "✈️ Telegram"),
    ("streaming", "🎬 Streaming"), ("social", "💬 Social"), ("developer", "🧑‍💻 Developer"),
    ("cloud", "☁️ Cloud Storage"), ("speedtest", "📶 Speed Test"),
    ("apple", "🍎 Apple"), ("microsoft", "🪟 Microsoft"), ("games", "🎮 Games"),
)


def published_nodes(nodes: tuple[Node, ...]) -> tuple[Node, ...]:
    published, endpoints = [], set()
    for node in nodes:
        endpoint = (node.protocol, node.server, node.port)
        if endpoint in endpoints:
            continue
        endpoints.add(endpoint)
        published.append(node)
    return tuple(published)


def priority_nodes(active: tuple[Node, ...]) -> tuple[tuple[Node, ...], tuple[Node, ...]]:
    ordered = sorted(active, key=lambda node: (node.priority, node.node_id))
    preferred = tuple(node for node in ordered if node.policy_role == "preferred")
    backup = tuple(node for node in ordered if node.policy_role == "backup")
    if active and not preferred:
        raise PublicationUnavailable("published manifest lacks a preferred node")
    return preferred, backup


def public_node(node: Node) -> dict:
    return {
        "id": node.node_id,
        "name": node.name,
        **asdict(node.publication),
        "region": node.region,
        "publicationState": "published",
        "accepted": True,
        "healthy": None,
        "policyRole": node.policy_role,
        "priority": node.priority,
        "acceptanceEvidence": {"ref": node.evidence_ref, "testedAt": node.tested_at,
                               "consumerClass": node.consumer_class, "tlsSni": "passed",
                               "authentication": "passed", "traffic": "passed",
                               "throughputMbps": node.qualified_mbps},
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


def subscription_body(password: str, nodes: tuple[Node, ...]) -> bytes:
    raw = "\n".join(node_uri(node, password) for node in require_published_nodes(published_nodes(nodes))) + "\n"
    return base64.b64encode(raw.encode())


def v2box_subscription_body(password: str, nodes: tuple[Node, ...]) -> bytes:
    """Return only protocols V2Box can import from this service."""
    compatible = require_published_nodes(tuple(node for node in published_nodes(nodes) if node.protocol == "hysteria2"))
    raw = "\n".join(node_uri(node, password) for node in compatible) + "\n"
    return base64.b64encode(raw.encode())


def mihomo_proxy(node: Node, password: str) -> list[str]:
    p = node.publication
    credential_field = "password"
    return [f"  - name: {json.dumps(node.name, ensure_ascii=False)}", f"    type: {p.protocol}",
            f"    server: {p.server}", f"    port: {p.port}", f"    {credential_field}: {json.dumps(password)}",
            f"    sni: {p.sni}", "    skip-cert-verify: false", "    udp: true"]


def mihomo_config(password: str, token: str, base_url: str, nodes: tuple[Node, ...]) -> bytes:
    active = require_published_nodes(published_nodes(nodes))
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


def shadowrocket_config(password: str, token: str, base_url: str, nodes: tuple[Node, ...],
                        profile_revision: str) -> bytes:
    active = require_published_nodes(published_nodes(nodes))
    names = [node.name for node in active]
    preferred, backup = priority_nodes(active)
    preferred_names = [node.name for node in preferred]
    backup_names = [node.name for node in backup]
    config_url = f"{base_url}/s/{token}/shadowrocket.conf?v={quote(profile_revision, safe='')}"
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
