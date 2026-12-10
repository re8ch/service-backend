"""Verify OIDC ID tokens (RS256) issued by Re8ch Dex, using its JWKS."""

from __future__ import annotations

import base64
import json
import time
import urllib.request

import importlib.util
from pathlib import Path

_spec = importlib.util.spec_from_file_location("agent_gateway_rsa", Path(__file__).with_name("rsa_pkcs1.py"))
rsa_pkcs1 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rsa_pkcs1)

LEEWAY = 60


class InvalidToken(ValueError):
    pass


def _b64(segment: str) -> bytes:
    return base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))


def _int(segment: str) -> int:
    return int.from_bytes(_b64(segment), "big")


class Verifier:
    """Verify tokens from exactly one issuer for exactly one audience."""

    def __init__(self, issuer: str, audience: str, fetch=None, ttl: int = 300):
        self.issuer = issuer.rstrip("/")
        self.audience = audience
        self.fetch = fetch or self._fetch
        self.ttl = ttl
        self._keys: dict = {}
        self._loaded = 0.0

    def _fetch(self, url: str) -> dict:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return json.loads(resp.read())

    def _key(self, kid: str):
        if kid not in self._keys or time.time() - self._loaded > self.ttl:
            config = self.fetch(f"{self.issuer}/.well-known/openid-configuration")
            if config.get("issuer", "").rstrip("/") != self.issuer:
                raise InvalidToken("discovery issuer mismatch")
            jwks = self.fetch(config["jwks_uri"])
            self._keys = {k["kid"]: (_int(k["n"]), _int(k["e"]))
                          for k in jwks.get("keys", []) if k.get("kty") == "RSA" and "kid" in k}
            self._loaded = time.time()
        if kid not in self._keys:
            raise InvalidToken("unknown signing key")
        return self._keys[kid]

    def verify(self, token: str, now: float | None = None) -> dict:
        try:
            header_b64, payload_b64, signature_b64 = token.split(".")
            header = json.loads(_b64(header_b64))
            claims = json.loads(_b64(payload_b64))
        except (ValueError, json.JSONDecodeError) as exc:
            raise InvalidToken("malformed token") from exc
        if header.get("alg") != "RS256":
            raise InvalidToken("only RS256 is accepted")
        key = self._key(header.get("kid", ""))
        try:
            signature = _b64(signature_b64)
        except ValueError as exc:
            raise InvalidToken("malformed signature") from exc
        if not rsa_pkcs1.verify(key[0], key[1], f"{header_b64}.{payload_b64}".encode(), signature):
            raise InvalidToken("bad signature")
        now = time.time() if now is None else now
        if claims.get("iss", "").rstrip("/") != self.issuer:
            raise InvalidToken("wrong issuer")
        audience = claims.get("aud")
        if self.audience not in (audience if isinstance(audience, list) else [audience]):
            raise InvalidToken("wrong audience")
        if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < now - LEEWAY:
            raise InvalidToken("expired")
        if isinstance(claims.get("nbf"), (int, float)) and claims["nbf"] > now + LEEWAY:
            raise InvalidToken("not yet valid")
        if not claims.get("sub"):
            raise InvalidToken("missing subject")
        return claims
