"""Credential-Broker-owned Harbor token exchange over a private Unix socket.

Provider material is supplied through the Runtime Registry binding projection.
This process has no Kubernetes API credentials and never resolves Secrets.
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any


TARGET_RE = re.compile(
    r"^registry\.re8ch\.com/(?:image/)?([a-z0-9][a-z0-9._-]*)/"
    r"([a-z0-9]+(?:[._-][a-z0-9]+)*(?:/[a-z0-9]+(?:[._-][a-z0-9]+)*)*)$")
DIGEST_RE = re.compile(r"^sha256:[a-f0-9]{64}$")
BINDING_RE = re.compile(r"^credential://harbor/([a-z0-9][a-z0-9._-]*)/[a-f0-9]{32}$")


class HarborScopedTokenExchange:
    def __init__(self, binding_ref: str, username: str, password: str,
                 opener=urllib.request.urlopen, now=time.time):
        if not binding_ref or not username or not password:
            raise RuntimeError("promotion provider projection is incomplete")
        match = BINDING_RE.fullmatch(binding_ref)
        if not match:
            raise RuntimeError("promotion provider binding reference is invalid")
        self.binding_ref, self.username, self.password = binding_ref, username, password
        self.tenant = match.group(1)
        self.opener, self.now = opener, now

    def exchange(self, request: dict[str, Any]) -> dict[str, Any]:
        expected = {"version", "operation", "binding_ref", "target_repository", "source_digest", "ttl_seconds"}
        if set(request) != expected:
            raise PermissionError("provider_request_fields")
        if request["version"] != 1 or request["operation"] != "registry-push-exchange":
            raise PermissionError("provider_operation")
        if request["binding_ref"] != self.binding_ref:
            raise PermissionError("provider_binding")
        target = str(request["target_repository"])
        match = TARGET_RE.fullmatch(target)
        if (not match or match.group(1) != self.tenant
                or (self.tenant == "compocv" and target != "registry.re8ch.com/compocv/processor-compocv-api")):
            raise PermissionError("provider_target")
        if not DIGEST_RE.fullmatch(str(request["source_digest"])):
            raise PermissionError("provider_digest")
        ttl = request["ttl_seconds"]
        if not isinstance(ttl, int) or not 30 <= ttl <= 600:
            raise PermissionError("provider_ttl")
        repository = target.removeprefix("registry.re8ch.com/")
        query = urllib.parse.urlencode({
            "service": "harbor-registry",
            "scope": "repository:" + repository + ":pull,push",
            "client_id": "re8ch-promotion-broker",
        })
        basic = base64.b64encode((self.username + ":" + self.password).encode()).decode()
        http = urllib.request.Request(
            "https://registry.re8ch.com/service/token?" + query,
            headers={"Authorization": "Basic " + basic, "Accept": "application/json"})
        try:
            with self.opener(http, timeout=5) as response:
                result = json.load(response)
        except (urllib.error.HTTPError, urllib.error.URLError) as error:
            raise RuntimeError("registry token exchange failed") from error
        token = result.get("token") or result.get("access_token")
        expires_in = result.get("expires_in")
        if not isinstance(token, str) or len(token) < 16 or not isinstance(expires_in, int):
            raise RuntimeError("registry token response is invalid")
        if not 1 <= expires_in <= ttl:
            raise RuntimeError("registry token lifetime exceeds broker grant")
        return {"token": token, "expiresAt": int(self.now()) + expires_in}


class SocketServer:
    def __init__(self, path: Path, provider: HarborScopedTokenExchange):
        self.path, self.provider = path, provider

    @staticmethod
    def _read(client: socket.socket, size: int) -> bytes:
        value = bytearray()
        while len(value) < size:
            chunk = client.recv(size - len(value))
            if not chunk:
                raise RuntimeError("socket request ended early")
            value.extend(chunk)
        return bytes(value)

    def serve(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.path.exists():
            self.path.unlink()
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(str(self.path))
            os.chmod(self.path, 0o600)
            server.listen(8)
            while True:
                client, _ = server.accept()
                with client:
                    try:
                        size = struct.unpack("!I", self._read(client, 4))[0]
                        if not 1 <= size <= 16_384:
                            raise PermissionError("provider_request_size")
                        result = self.provider.exchange(json.loads(self._read(client, size)))
                    except Exception:
                        result = {"error": "provider_denied"}
                    payload = json.dumps(result, separators=(",", ":")).encode()
                    client.sendall(struct.pack("!I", len(payload)) + payload)


def projected(path: Path) -> str:
    value = path.read_text().strip()
    if not value:
        raise RuntimeError("Runtime Registry binding projection is incomplete")
    return value


def main():
    root = Path(os.environ.get("RUNTIME_REGISTRY_BINDING_PATH", "/var/run/runtime-registry-binding"))
    provider = HarborScopedTokenExchange(
        projected(root / "binding-ref"), projected(root / "username"), projected(root / "password"))
    SocketServer(Path(os.environ.get("REGISTRY_PROVIDER_SOCKET", "/run/registry-provider/exchange.sock")), provider).serve()


if __name__ == "__main__":
    main()
