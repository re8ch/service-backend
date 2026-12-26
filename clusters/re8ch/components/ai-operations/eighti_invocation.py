"""Optional TLS-only installation gate for the two approved directory reads."""
import hashlib
import http.client
import json
import os
import re
import ssl
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from invocation_token_issuer import AuthorityUnavailable

# Keep the installation principal and the user's active organization independent.
INSTALLATION = ("https://kubernetes.default.svc.cluster.local", "re8ch", "eighti-runtime",
                "1342d85b-a955-4065-a00d-83b72437ec96")
READS = {
    "tool://8iops/agent-directory": ("toolbind_25639cb8c44307a2fd86331036e1f53a", "agents.read"),
    "tool://8iops/tool-catalog": ("toolbind_bfb96f8e37c9abfa3b12958af32cda9e", "catalog.read"),
}
AUDIENCE = "https://eighti.service.re8ch.com"
FIELDS = {"subjectToken", "subject", "activeOrgRef", "toolRef", "bindingRef", "scopes",
          "audience", "maxTtlSeconds"}


def verify_installation(header):
    # The gateway performs a fresh bound-Pod TokenReview for this audience.
    if not header or len(header) > 8192 or not re.fullmatch(r"Bearer [a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+\.[a-zA-Z0-9_-]+", header):
        raise PermissionError
    conn = http.client.HTTPSConnection("auth-origin.re8ch.com", timeout=6)
    try:
        conn.request("POST", "/internal/v1/installation/identity", body=b"",
                     headers={"Authorization": header, "Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise PermissionError
        raw = response.read(8193)
        if len(raw) > 8192:
            raise PermissionError
        principal = json.loads(raw)
    finally:
        conn.close()
    subject = "svc:" + hashlib.sha256(json.dumps(INSTALLATION, separators=(",", ":")).encode()).hexdigest()
    if (not isinstance(principal, dict) or
            tuple(principal.get(k) for k in ("issuer", "organization", "installation", "accountUID")) != INSTALLATION
            or principal.get("serviceSubject") != subject):
        raise PermissionError


def consumer_binding(tenant, tool):
    # Operator-provisioned installation pins, never supplied by an HTTP caller.
    if tenant == "8iops":
        return READS[tool][0]
    pins = json.loads(os.environ.get("EIGHTI_CONSUMER_READ_BINDINGS", "[]"))
    if not isinstance(pins, list) or len(pins) > 256:
        raise PermissionError
    seen = {value[0] for value in READS.values()}
    approved = {}
    for row in pins:
        if not isinstance(row, dict) or set(row) != {"tenant", "tool", "binding"}:
            raise PermissionError
        org, ref, binding = row["tenant"], row["tool"], row["binding"]
        if (not isinstance(org, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,127}", org)
                or org in ("admin", "8iops") or not isinstance(ref, str) or ref not in READS
                or not isinstance(binding, str) or not re.fullmatch(r"toolbind_[a-f0-9]{32}", binding)
                or binding in seen or (org, ref) in approved):
            raise PermissionError
        approved[org, ref] = binding
        seen.add(binding)
    if not isinstance(tenant, str) or (tenant, tool) not in approved:
        raise PermissionError
    return approved[tenant, tool]


def delegated_read(issuer, request):
    if not isinstance(request, dict) or request.keys() != FIELDS:
        raise ValueError
    if not isinstance(request["toolRef"], str) or request["toolRef"] not in READS:
        raise PermissionError
    tenant = request["activeOrgRef"]
    binding = consumer_binding(tenant, request["toolRef"])
    scope = READS[request["toolRef"]][1]
    ttl = request["maxTtlSeconds"]
    if (request["audience"] != AUDIENCE or
            request["bindingRef"] != binding or request["scopes"] != [scope] or
            type(ttl) is not int or not 1 <= ttl <= 300 or not isinstance(request["subject"], str)):
        raise PermissionError
    # The existing issuer verifies the human session, active membership and
    # current binding. The caller's claims never determine the signed values.
    result = issuer.issue(request)
    expected = {"sub": request["subject"], "active_org_ref": tenant, "owner_org_ref": "8iops",
                "aud": AUDIENCE, "tool_ref": request["toolRef"], "binding_ref": binding, "scopes": [scope]}
    if not 1 <= result["expiresIn"] <= ttl or any(result["claims"].get(k) != v for k, v in expected.items()):
        raise PermissionError
    return {key: result[key] for key in ("accessToken", "expiresIn", "scopes")}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def reply(self, status, data):
        body = json.dumps(data, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        try:
            if ("Transfer-Encoding" in self.headers or len(self.headers.get_all("Content-Length", [])) != 1
                    or self.headers.get_content_type() != "application/json"):
                raise ValueError
            length = int(self.headers["Content-Length"])
            if not 0 < length <= 32768:
                raise ValueError
            raw = self.rfile.read(length)
            if self.path != "/v1/invocation-tokens":
                return self.reply(404, {"error": "not_found"})
            if ("X-Tenant-Service-Token" in self.headers or "X-Tenant-Caller" in self.headers
                    or len(self.headers.get_all("Authorization", [])) != 1):
                raise PermissionError
            verify_installation(self.headers["Authorization"])
            data = delegated_read(self.server.issuer(), json.loads(raw))
        except PermissionError:
            return self.reply(403, {"error": "invocation_not_authorized"})
        except (ValueError, RecursionError):
            return self.reply(400, {"error": "invalid_invocation_request"})
        except (AuthorityUnavailable, OSError, http.client.HTTPException):
            return self.reply(503, {"error": "authority_unavailable"})
        self.reply(200, data)


class TLSServer(ThreadingHTTPServer):
    def __init__(self, address, directory, issuer):
        self.directory = Path(directory)
        self.issuer = issuer
        self.tls_context()
        super().__init__(address, Handler)

    def tls_context(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.directory / "tls.crt", self.directory / "tls.key")
        return ctx

    def finish_request(self, request, address):
        # Handshake in a worker and pick up projected certificate rotations.
        request.settimeout(10)
        try:
            with self.tls_context().wrap_socket(request, server_side=True) as secure:
                super().finish_request(secure, address)
        except OSError:
            return


def start(issuer):
    directory = os.environ.get("EIGHTI_INVOCATION_TLS_DIR")
    if directory:
        server = TLSServer(("0.0.0.0", 19451), directory, issuer)
        threading.Thread(target=server.serve_forever, name="eighti-invocation", daemon=True).start()
