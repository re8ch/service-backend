#!/usr/bin/env python3
"""Agent gateway HTTP service: OIDC caller -> identity group -> act via the Delivery App.

POST /v1/merge  Authorization: Bearer <Dex ID token>
                {"repository": "owner/name", "pull_request": 12, "head_sha": "<40 hex>"}
GET  /healthz

The caller only ever presents its own short-lived OIDC token. The App private
key stays in the pod; installation tokens are minted per request, scoped to the
one target repository, and never returned. Every request writes one JSON audit
line to stdout.
"""

from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent


def _load(name: str, filename: str):
    # Unique module names: other services in this repository also have a
    # top-level `server`/`gateway`, so never touch sys.path.
    import importlib.util
    spec = importlib.util.spec_from_file_location(name, HERE / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


gateway = _load("agent_gateway_gateway", "gateway.py")
oidc = _load("agent_gateway_oidc", "oidc.py")

identities = gateway.identities
API = "https://api.github.com"
MAX_BODY = 4096


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def app_jwt(app_id: str, key_file: str) -> str:
    now = int(time.time())
    unsigned = (_b64url(json.dumps({"alg": "RS256", "typ": "JWT"}).encode()) + "." +
                _b64url(json.dumps({"iat": now - 60, "exp": now + 540, "iss": str(app_id)}).encode()))
    n, d = oidc.rsa_pkcs1.private_key_from_pem(Path(key_file).read_text(encoding="utf-8"))
    return f"{unsigned}.{_b64url(oidc.rsa_pkcs1.sign(n, d, unsigned.encode()))}"


class RestAPI:
    """Same get/request/pages surface the broker functions expect, over urllib."""

    def __init__(self, token: str, scheme: str = "token"):
        self.auth = f"{scheme} {token}"

    def request(self, path: str, *, method: str = "GET", data: dict | None = None):
        req = urllib.request.Request(f"{API}{path}", method=method,
                                     data=None if data is None else json.dumps(data).encode(),
                                     headers={"Accept": "application/vnd.github+json", "Authorization": self.auth,
                                              "X-GitHub-Api-Version": "2022-11-28",
                                              "User-Agent": "re8ch-agent-gateway"})
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                text = resp.read().decode()
                return json.loads(text) if text.strip() else {}
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"GitHub API {method} {path} failed: {exc.read().decode(errors='replace')[:300]}"
                               f" (HTTP {exc.code})") from None

    def get(self, path: str):
        return self.request(path)

    def pages(self, path: str) -> list:
        results = []
        for page in range(1, 101):
            join = "&" if "?" in path else "?"
            items = self.get(f"{path}{join}per_page=100&page={page}")
            results.extend(items)
            if len(items) < 100:
                return results
        raise ValueError("pagination limit exceeded")


def repo_token(app_id: str, key_file: str, repository: str) -> str:
    jwt = RestAPI(app_jwt(app_id, key_file), "Bearer")
    installation = jwt.get(f"/repos/{repository}/installation")
    owner, name = repository.split("/")
    token = jwt.request(f"/app/installations/{installation['id']}/access_tokens", method="POST",
                        data={"repositories": [name],
                              "permissions": {"contents": "write", "pull_requests": "write", "checks": "write"}})
    return token["token"]


class Gateway:
    def __init__(self, verifier, identity_path: Path, token_for, api_for=RestAPI, bot_login: str = ""):
        self.verifier = verifier
        self.identity_path = identity_path
        self.token_for = token_for
        self.api_for = api_for
        self.bot_login = bot_login

    def handle_merge(self, bearer: str, body: dict) -> tuple[int, dict]:
        try:
            claims = self.verifier.verify(bearer)
        except oidc.InvalidToken as exc:
            return 401, {"error": f"invalid token: {exc}"}
        caller = identities.resolve_oidc(identities.load(self.identity_path), claims["iss"], claims["sub"])
        record = {"issuer": claims["iss"], "subject": claims["sub"], "action": "merge"}
        if caller is None:
            return 403, {"error": "token is valid but not bound to any identity", **record}
        repository = str(body.get("repository", ""))
        head_sha = str(body.get("head_sha", "")).lower()
        number = body.get("pull_request")
        if (not gateway.REPO_PATTERN.match(repository) or not gateway.SHA_PATTERN.match(head_sha)
                or not isinstance(number, int) or number <= 0):
            return 400, {"error": "need repository owner/name, integer pull_request, 40-hex head_sha"}
        record.update(identity=caller["name"], email=caller["email"], group=caller["group"],
                      repository=repository, pull_request=number, head_sha=head_sha)
        if caller["merge"] == "never":
            return 403, {**record, "outcome": "refused", "reason": f"group {caller['group']} may not merge"}
        if repository.split("/")[0] not in gateway.broker.ALLOWED_ORGS:
            return 403, {**record, "outcome": "refused", "reason": "organization is not in the enterprise allowlist"}
        api = self.api_for(self.token_for(repository))
        outcome, reason = gateway.merge(api, caller, repository, number, head_sha, self.bot_login)
        status = {"merged": 200, "waiting": 202}.get(outcome, 409)
        return status, {**record, "outcome": outcome, "reason": reason}


def make_handler(service: Gateway):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, payload: dict) -> None:
            body = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # audit lines only
            return

        def do_GET(self):
            self._send(200, {"ok": True}) if self.path == "/healthz" else self._send(404, {"error": "not found"})

        def do_POST(self):
            if self.path != "/v1/merge":
                return self._send(404, {"error": "not found"})
            auth = self.headers.get("Authorization", "")
            length = int(self.headers.get("Content-Length") or 0)
            if not auth.startswith("Bearer ") or length > MAX_BODY:
                return self._send(401 if not auth.startswith("Bearer ") else 413, {"error": "bad request"})
            try:
                body = json.loads(self.rfile.read(length) or b"{}")
                status, payload = service.handle_merge(auth[7:].strip(), body if isinstance(body, dict) else {})
            except (ValueError, RuntimeError) as exc:
                status, payload = 502, {"error": str(exc)[:300]}
            print(json.dumps({"ts": int(time.time()), "status": status, **payload}), flush=True)
            self._send(status, payload)
    return Handler


def main() -> None:
    key_file = os.environ["GATEWAY_APP_KEY_FILE"]
    app_id = Path(os.environ["GATEWAY_APP_ID_FILE"]).read_text(encoding="utf-8").strip() \
        if os.environ.get("GATEWAY_APP_ID_FILE") else os.environ["GATEWAY_APP_ID"]
    oidc.rsa_pkcs1.private_key_from_pem(Path(key_file).read_text(encoding="utf-8"))  # fail fast
    service = Gateway(
        oidc.Verifier(os.environ.get("GATEWAY_OIDC_ISSUER", "https://dex.re8ch.com"),
                      os.environ.get("GATEWAY_OIDC_AUDIENCE", "re8ch-agent-gateway")),
        Path(os.environ.get("GATEWAY_IDENTITIES", identities.PATH)),
        lambda repository: repo_token(app_id, key_file, repository),
        bot_login=os.environ.get("GATEWAY_BOT_LOGIN", "re8ch-enterprise-delivery[bot]"),
    )
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), make_handler(service)).serve_forever()


if __name__ == "__main__":
    main()
