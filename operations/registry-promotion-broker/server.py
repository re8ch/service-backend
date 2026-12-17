"""HTTPS-facing adapter for the one-run registry promotion broker."""

from __future__ import annotations

import base64
import json
import os
import socket
import sqlite3
import struct
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives import hashes

from registry_promotion_runtime import AUDIENCE, ISSUER, Denied, IdentityPolicy, PromotionBroker


def _decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


class GitHubOIDCVerifier:
    def __init__(self, now=time.time, fetch=urllib.request.urlopen):
        self.now, self.fetch, self.cached = now, fetch, (0, {})

    def _keys(self) -> dict[str, dict[str, Any]]:
        if self.cached[0] > self.now():
            return self.cached[1]
        with self.fetch(ISSUER + "/.well-known/openid-configuration", timeout=5) as response:
            discovery = json.load(response)
        if discovery.get("issuer") != ISSUER or discovery.get("jwks_uri") != ISSUER + "/.well-known/jwks":
            raise Denied("oidc_discovery")
        with self.fetch(discovery["jwks_uri"], timeout=5) as response:
            keys = {item["kid"]: item for item in json.load(response).get("keys", [])}
        self.cached = (self.now() + 300, keys)
        return keys

    def verify(self, token: str) -> dict[str, Any]:
        parts = token.split(".")
        if len(parts) != 3:
            raise Denied("oidc_format")
        try:
            header, claims = json.loads(_decode(parts[0])), json.loads(_decode(parts[1]))
        except Exception as error:
            raise Denied("oidc_format") from error
        if header.get("alg") != "RS256" or not header.get("kid"):
            raise Denied("oidc_algorithm")
        key = self._keys().get(header["kid"])
        if not key or key.get("kty") != "RSA" or key.get("use") not in (None, "sig"):
            raise Denied("oidc_key")
        public = rsa.RSAPublicNumbers(
            int.from_bytes(_decode(key["e"]), "big"), int.from_bytes(_decode(key["n"]), "big")
        ).public_key()
        try:
            public.verify(_decode(parts[2]), (parts[0] + "." + parts[1]).encode(),
                          padding.PKCS1v15(), hashes.SHA256())
        except Exception as error:
            raise Denied("oidc_signature") from error
        current = int(self.now())
        if claims.get("iss") != ISSUER or claims.get("aud") != AUDIENCE:
            raise Denied("oidc_issuer_audience")
        if not isinstance(claims.get("exp"), int) or claims["exp"] <= current:
            raise Denied("oidc_expired")
        if not isinstance(claims.get("iat"), int) or not current - 300 <= claims["iat"] <= current + 30:
            raise Denied("oidc_iat")
        if isinstance(claims.get("nbf"), int) and claims["nbf"] > current + 30:
            raise Denied("oidc_nbf")
        return claims


class SocketRegistryProvider:
    """Exchange through a broker-owned Unix socket; never through Kubernetes Secrets."""

    def __init__(self, path: str):
        self.path = path

    def exchange(self, **request) -> dict[str, Any]:
        payload = json.dumps({"version": 1, "operation": "registry-push-exchange", **request},
                             separators=(",", ":")).encode()
        if len(payload) > 16_384:
            raise RuntimeError("provider request exceeds bound")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
            client.settimeout(5)
            client.connect(self.path)
            client.sendall(struct.pack("!I", len(payload)) + payload)
            size = struct.unpack("!I", self._read(client, 4))[0]
            if size > 16_384:
                raise RuntimeError("provider response exceeds bound")
            chunks = self._read(client, size)
        result = json.loads(chunks)
        if set(result) != {"token", "expiresAt"}:
            raise RuntimeError("provider returned unexpected fields")
        return result

    @staticmethod
    def _read(client: socket.socket, size: int) -> bytes:
        value = bytearray()
        while len(value) < size:
            chunk = client.recv(size - len(value))
            if not chunk:
                raise RuntimeError("provider response ended early")
            value.extend(chunk)
        return bytes(value)


def load_policy(path: Path) -> IdentityPolicy:
    value = json.loads(path.read_text())
    if set(value) != {"repository", "workflow", "workflowSha", "environment"}:
        raise RuntimeError("registry promotion policy has unexpected fields")
    return IdentityPolicy(value["repository"], value["workflow"], value["workflowSha"], value["environment"],
                          approval_path=os.environ["REGISTRY_PROMOTION_APPROVAL"])


class Handler(BaseHTTPRequestHandler):
    server_version = "re8ch-registry-promotion-broker"

    def log_message(self, _format, *_args):
        return

    def _write(self, status: int, value: dict[str, Any]):
        data = json.dumps(value, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _claims(self):
        header = self.headers.get("Authorization", "")
        if not header.startswith("Bearer ") or len(header) > 16_384:
            raise Denied("authorization")
        return self.server.verifier.verify(header[7:])

    def _body(self):
        size = int(self.headers.get("Content-Length", "0"))
        if not 1 <= size <= 16_384:
            raise Denied("request_size")
        return json.loads(self.rfile.read(size))

    def do_GET(self):
        if self.path == "/healthz":
            return self._write(200, {"status": "ok"})
        self._write(404, {"error": "not_found"})

    def do_POST(self):
        try:
            claims, body = self._claims(), self._body()
            if self.path == "/v1/registry-promotions/plan":
                result = self.server.broker.plan(claims, body)
            elif self.path == "/v1/registry-promotions":
                plan_hash = str(body.pop("planHash", ""))
                result = self.server.broker.apply(claims, body, plan_hash)
            elif self.path.endswith("/exchange"):
                session = "promotion://" + self.path.split("/")[-2]
                if body != {}:
                    raise Denied("request_fields")
                result = self.server.broker.exchange(claims, session)
            elif self.path.endswith("/revoke"):
                session = "promotion://" + self.path.split("/")[-2]
                if body != {}:
                    raise Denied("request_fields")
                result = self.server.broker.revoke(claims, session)
            else:
                return self._write(404, {"error": "not_found"})
            self._write(200, result)
        except Denied as error:
            self._write(403, {"error": error.code})
        except (ValueError, json.JSONDecodeError):
            self._write(400, {"error": "invalid_request"})
        except Exception:
            self._write(503, {"error": "broker_unavailable"})


def main():
    policy = load_policy(Path(os.environ["REGISTRY_PROMOTION_POLICY"]))
    db = sqlite3.connect(os.environ.get("REGISTRY_PROMOTION_DB", "/var/lib/registry-promotion/state.db"),
                         check_same_thread=False)
    provider = SocketRegistryProvider(os.environ.get("REGISTRY_PROVIDER_SOCKET", "/run/registry-provider/exchange.sock"))
    server = HTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler)
    server.broker = PromotionBroker(db, provider, policy)
    server.verifier = GitHubOIDCVerifier()
    server.serve_forever()


if __name__ == "__main__":
    main()
