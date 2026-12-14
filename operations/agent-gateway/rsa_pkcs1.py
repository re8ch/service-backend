"""Minimal RSASSA-PKCS1-v1_5 / SHA-256 for the gateway, standard library only.

The gateway pod image ships Python and PyYAML but not `cryptography` or the
openssl CLI, so RS256 signing (GitHub App JWT) and verification (Dex ID tokens)
are done here. Verification rebuilds the full expected encoding and compares
it in constant time, which rules out the classic lenient-parsing forgeries.
"""

from __future__ import annotations

import base64
import hashlib
import hmac

SHA256_DIGEST_INFO = bytes.fromhex("3031300d060960864801650304020105000420")


def _encode(message: bytes, k: int) -> bytes:
    t = SHA256_DIGEST_INFO + hashlib.sha256(message).digest()
    if k < len(t) + 11:
        raise ValueError("modulus too short")
    return b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


def verify(n: int, e: int, message: bytes, signature: bytes) -> bool:
    k = (n.bit_length() + 7) // 8
    if len(signature) != k or n.bit_length() < 2048:
        return False
    s = int.from_bytes(signature, "big")
    if s >= n:
        return False
    em = pow(s, e, n).to_bytes(k, "big")
    return hmac.compare_digest(em, _encode(message, k))


def sign(n: int, d: int, message: bytes) -> bytes:
    k = (n.bit_length() + 7) // 8
    return pow(int.from_bytes(_encode(message, k), "big"), d, n).to_bytes(k, "big")


def _der(data: bytes, pos: int) -> tuple[int, int, int]:
    """Return (tag, content_start, content_end) of the DER element at pos."""
    tag = data[pos]
    length = data[pos + 1]
    pos += 2
    if length & 0x80:
        count = length & 0x7F
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    return tag, pos, pos + length


def _children(data: bytes, start: int, end: int) -> list[tuple[int, int, int]]:
    items = []
    while start < end:
        tag, cs, ce = _der(data, start)
        items.append((tag, cs, ce))
        start = ce
    return items


def private_key_from_pem(pem: str) -> tuple[int, int]:
    """Return (n, d) from a PKCS#1 or PKCS#8 RSA private key PEM."""
    body = "".join(line for line in pem.strip().splitlines() if not line.startswith("-----"))
    der = base64.b64decode(body)
    tag, cs, ce = _der(der, 0)
    fields = _children(der, cs, ce)
    if "BEGIN PRIVATE KEY" in pem:  # PKCS#8: version, algorithm, OCTET STRING(PKCS#1)
        _, os_start, os_end = fields[2]
        der = der[os_start:os_end]
        tag, cs, ce = _der(der, 0)
        fields = _children(der, cs, ce)
    ints = [int.from_bytes(der[s:e], "big") for t, s, e in fields if t == 0x02]
    if len(ints) < 4:
        raise ValueError("not an RSA private key")
    return ints[1], ints[3]
