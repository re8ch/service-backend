"""Deterministic, namespaced resources for one isolated merchant workspace."""
import re

PLATFORMS = {
    "re8ch-merchant": "wed2c ebay amazon jd taobao cj hypersku wiio eprolo metricool meta youtube tiktok instagram admitad sourcinbox litcommerce channable".split(),
}
LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
NS = "k8s:io.kubernetes.pod.namespace"
APP = "k8s:app"
SA = "k8s:io.cilium.k8s.policy.serviceaccount"
PORTAL = {NS: "re8ch-merchant", APP: "merchant-portal", SA: "merchant-portal"}


def resource(api, kind, name, namespace, spec):
    return {"apiVersion": api, "kind": kind, "metadata": {"namespace": namespace, "name": name,
            "labels": {"tenancy.re8ch.com/tenant": "re8ch"}}, "spec": spec}


def render(platform, namespace, hosts):
    if platform not in PLATFORMS.get(namespace, ()):
        raise ValueError("unreviewed platform or namespace")
    if not isinstance(hosts, (list, tuple, set, frozenset)) or not hosts:
        raise ValueError("explicit DNS names required")
    names = sorted(set(hosts))
    for host in names:
        labels = host.split(".")
        if (len(labels) < 2 or len(host) > 253 or not all(LABEL.fullmatch(x) for x in labels)
                or not labels[-1].isalpha() or labels[-1] in ("local", "internal", "localhost", "svc", "arpa")):
            raise ValueError("expected exact public DNS names")
    name = f"merchant-{platform}-a"
    selector = {"app": "merchant-workspace", "platform": platform, "account": "a"}
    service = resource("v1", "Service", name, namespace, {
        "type": "ClusterIP", "selector": dict(selector),
        "ports": [{"name": "https", "port": 8787, "targetPort": 8787, "protocol": "TCP"}]})
    default = resource("networking.k8s.io/v1", "NetworkPolicy", name, namespace, {
        "podSelector": {"matchLabels": dict(selector)}, "policyTypes": ["Ingress", "Egress"]})
    # Tenant baseline separately permits same-tenant ingress. Deny its complement explicitly.
    other = [{"matchExpressions": [{"key": NS, "operator": "Exists"},
                                    {"key": NS, "operator": "NotIn", "values": [PORTAL[NS]]}]}]
    for key in (APP, SA):
        other.append({"matchLabels": {NS: PORTAL[NS]},
                      "matchExpressions": [{"key": key, "operator": "NotIn", "values": [PORTAL[key]]}]})
    blocked_ports = [{"port": "1", "endPort": 8786, "protocol": "TCP"},
                     {"port": "8788", "endPort": 65535, "protocol": "TCP"},
                     {"port": "0", "protocol": "UDP"}, {"port": "0", "protocol": "SCTP"}]
    dns = {"toEndpoints": [{"matchLabels": {NS: "kube-system",
            "k8s:app.kubernetes.io/name": "advanced-fabric-doh"}}],
           "toPorts": [{"ports": [{"port": "53", "protocol": p} for p in ("UDP", "TCP")],
                        "rules": {"dns": [{"matchName": h} for h in names]}}]}
    https = {"toFQDNs": [{"matchName": h} for h in names],
             "toPorts": [{"ports": [{"port": "443", "protocol": "TCP"}], "serverNames": names}]}
    policy = resource("cilium.io/v2", "CiliumNetworkPolicy", name, namespace, {
        "endpointSelector": {"matchLabels": {"k8s:" + k: v for k, v in selector.items()}},
        "ingress": [{"fromEndpoints": [{"matchLabels": dict(PORTAL)}],
                     "toPorts": [{"ports": [{"port": "8787", "protocol": "TCP"}]}]}],
        "ingressDeny": [{"fromEntities": ["ingress"]}, {"fromEndpoints": other},
                        {"fromEndpoints": [{"matchLabels": dict(PORTAL)}],
                         "toPorts": [{"ports": blocked_ports}]}],
        "egress": [dns, https]})
    server = certificate(name, name + "-tls", ["server auth"],
                         dnsNames=[name + ".re8ch.com", name + "." + namespace + ".svc.cluster.local"])
    return [service, default, policy, server]


def certificate(name, secret, usages, *, issuer="merchant-ca", **spec):
    return resource("cert-manager.io/v1", "Certificate", name, "re8ch-merchant", {
        "secretName": secret, "issuerRef": {"group": "cert-manager.io", "kind": "Issuer", "name": issuer},
        "privateKey": {"algorithm": "ECDSA", "size": 256, "rotationPolicy": "Always"},
        "duration": "2160h", "renewBefore": "360h", "usages": usages, **spec})


def certificates():
    bootstrap = resource("cert-manager.io/v1", "Issuer", "merchant-bootstrap", "re8ch-merchant",
                         {"selfSigned": {}})
    ca = certificate("merchant-ca", "merchant-ca", ["cert sign", "crl sign", "digital signature"],
                     issuer="merchant-bootstrap", commonName="Merchant workspace CA",
                     isCA=True, duration="43800h", renewBefore="4380h")
    issuer = resource("cert-manager.io/v1", "Issuer", "merchant-ca", "re8ch-merchant",
                      {"ca": {"secretName": "merchant-ca"}})
    client = certificate("merchant-portal-client", "merchant-portal-client", ["client auth"],
                         commonName="merchant-portal")
    return [bootstrap, ca, issuer, client]


def infrastructure():
    from pathlib import Path
    import json
    from urllib.parse import urlparse
    root = Path(__file__).parent
    ns = "re8ch-merchant"
    data = {f: (root / f).read_text() for f in ("destinations.json", "workspace.mjs", "profile.mjs")}
    pages = json.loads(data["destinations.json"])
    if set(pages) != set(PLATFORMS[ns]):
        raise ValueError("platform mismatch")
    extra = {
        "wed2c":"www.wed2c.com static.wed2c.com",
        "ebay":"signin.ebay.com ir.ebaystatic.com i.ebayimg.com",
        "amazon":"www.amazon.com m.media-amazon.com images-na.ssl-images-amazon.com",
        "jd":"passport.jd.com sso.jd.com misc.360buyimg.com storage.360buyimg.com",
        "taobao":"login.taobao.com passport.taobao.com g.alicdn.com img.alicdn.com",
        "metricool":"metricool.com",
        "meta":"www.facebook.com static.xx.fbcdn.net connect.facebook.net",
        "youtube":"www.youtube.com accounts.google.com www.gstatic.com accounts.gstatic.com i.ytimg.com",
        "tiktok":"sf16-website-login.neutral.ttwstatic.com lf16-tiktok-web.ttwstatic.com",
        "instagram":"static.cdninstagram.com www.facebook.com",
        "cj":"cjdropshipping.com app.cjdropshipping.com",
        "admitad":"www.admitad.com login.admitad.com",
        "hypersku":"www.hypersku.com", "wiio":"www.wiio.io", "eprolo":"app.eprolo.com www.eprolo.com",
        "sourcinbox":"www.sourcinbox.com", "litcommerce":"litcommerce.com",
        "channable":"www.channable.com",
    }
    result = certificates()
    for kind, name in (("ServiceAccount","merchant-portal"), ("ConfigMap","merchant-workspace-v1")):
        obj = resource("v1",kind,name,ns,{})
        del obj["spec"]
        obj.update({"automountServiceAccountToken":False} if kind=="ServiceAccount" else {"immutable": True,"data":data})
        result.append(obj)
    for platform, targets in pages.items():
        hosts=set(extra[platform].split())
        for target in targets.values():
            u=urlparse(target)
            if u.scheme!="https" or u.netloc!=u.hostname or u.fragment or u.query:
                raise ValueError("invalid destination")
            hosts.add(u.hostname)
        result.extend(render(platform,ns,hosts))
    return result


def portal_policy():
    namespace = "re8ch-merchant"
    identity = "db-rw.re8ch.com"
    tls = [{"ports":[{"port":"443","protocol":"TCP"}], "serverNames":[identity]}]
    port = [{"ports":[{"port":"8787","protocol":"TCP"}]}]
    return resource("cilium.io/v2","CiliumNetworkPolicy","merchant-portal-private",namespace,{
        "endpointSelector":{"matchLabels":{APP:"merchant-portal"}},
        "ingressDeny":[{"fromEndpoints":[{"matchExpressions":[{"key":NS,"operator":"Exists"}]}]}],
        "ingress":[{"fromEntities":["ingress"],"toPorts":port}],
        "egress":[
            {"toEndpoints":[{"matchLabels":{NS:"kube-system","k8s:app.kubernetes.io/name":"advanced-fabric-doh"}}],
             "toPorts":[{"ports":[{"port":"53","protocol":p} for p in ("TCP","UDP")],
                         "rules":{"dns":[{"matchPattern":"*"}]}}]},
            {"toEndpoints":[{"matchLabels":{NS:namespace,APP:"merchant-workspace"}}],"toPorts":port},
            {"toFQDNs":[{"matchName":identity}],"toPorts":tls},
            {"toEntities":["host"],"toPorts":tls}]})
