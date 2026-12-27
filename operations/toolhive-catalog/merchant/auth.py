"""PG Identity native public client. Tokens live only for the current process."""
import base64
import hashlib
import http.client
import json
import secrets
import subprocess
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

HOST = "db-rw.re8ch.com"
ISSUER = "https://" + HOST + "/auth/v1"
CALLBACK = "/oauth/callback"


class AuthError(Exception):
    pass


def post(path, value, *, form=False):
    conn = http.client.HTTPSConnection(HOST, timeout=20)
    try:
        data = urlencode(value) if form else json.dumps(value)
        mime = "application/x-www-form-urlencoded" if form else "application/json"
        conn.request("POST", "/auth/v1/oauth/" + path, data,
                     {"Content-Type": mime, "Accept": "application/json"})
        res = conn.getresponse()
        if res.status not in (200, 201):
            raise AuthError(f"{path} failed with HTTP {res.status}")
        raw = res.read(65537)
        if len(raw) > 65536:
            raise AuthError("oversize identity response")
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise AuthError("invalid identity response")
        return result
    finally:
        conn.close()


class Callback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass  # Code-bearing requests must never enter a log.

    def do_GET(self):
        target = urlsplit(self.path)
        params = parse_qs(target.query, keep_blank_values=True)
        ok = (target.path == CALLBACK and not target.netloc and not target.scheme
              and self.headers.get_all("Host") == [self.server.authority]
              and params.get("state") == [self.server.state]
              and params.get("iss", [ISSUER]) == [ISSUER])
        if ok:
            codes = params.get("code", [])
            self.server.code = codes[0] if len(codes) == 1 and "error" not in params else ""
        self.send_response(200 if ok and self.server.code else 400)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(("已收到授权回调，可关闭此页。" if ok and self.server.code
                          else "未获得授权。").encode())


class Listener(HTTPServer):
    allow_reuse_address = False
    code = None

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Callback)
        self.authority = "127.0.0.1:" + str(self.server_port)
        self.state = secrets.token_urlsafe(32)

    def get_request(self):
        sock, address = super().get_request()
        sock.settimeout(3)
        return sock, address

    def handle_error(self, *args):
        pass


def login():
    with Listener() as listener:
        redirect = "http://" + listener.authority + CALLBACK
        info = post("clients/register", {
            "client_name": "RE8CH Merchant Catalog",
            "redirect_uris": [redirect],
            "response_types": ["code"],
            "grant_types": ["authorization_code"],
            "token_endpoint_auth_method": "none",
        })
        client = info.get("client_id")
        if (not client or info.get("client_secret") or info.get("redirect_uris") != [redirect]
                or info.get("token_endpoint_auth_method") != "none"):
            raise AuthError("unexpected public client registration")
        verifier = secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        query = urlencode({"client_id": client, "redirect_uri": redirect, "scope": "openid",
                           "response_type": "code", "state": listener.state,
                           "code_challenge": challenge, "code_challenge_method": "S256"})
        opened = subprocess.run(["open", "-a", "Google Chrome", ISSUER + "/oauth/authorize?" + query],
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if opened.returncode:
            raise AuthError("could not open Chrome")
        print("Waiting for PG Identity authorization in Chrome", flush=True)
        deadline = time.monotonic() + 300
        listener.timeout = 1
        while listener.code is None and time.monotonic() < deadline:
            listener.handle_request()
        if not listener.code:
            raise AuthError("authorization denied or timed out")
        result = post("token", {"client_id": client, "redirect_uri": redirect,
                                "grant_type": "authorization_code", "code": listener.code,
                                "code_verifier": verifier}, form=True)
        if result.get("token_type", "").lower() != "bearer" or not result.get("access_token"):
            raise AuthError("unexpected token response")
        return result["access_token"].encode("ascii")
