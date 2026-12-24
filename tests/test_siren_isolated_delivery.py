import base64
import hashlib
import json
import sqlite3
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ed25519, padding, rsa


def encode(value):
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode()


@pytest.fixture
def custody(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] /
                                   "operations/releases/tenant-platform-bootstrap/siren-payment-credentials"))
    import isolated_delivery as adapter
    monkeypatch.setattr(adapter, "TRUST", tmp_path)
    monkeypatch.setattr(adapter, "LEDGER", tmp_path / "receipts.sqlite")
    monkeypatch.setattr(adapter, "WRITER_TOKEN", tmp_path / "token")
    adapter.WRITER_TOKEN.write_text("isolated-fixture")
    db = sqlite3.connect(adapter.LEDGER)
    db.execute("CREATE TABLE spent(receipt TEXT PRIMARY KEY)")
    db.close()
    authority = ed25519.Ed25519PrivateKey.generate()
    (tmp_path / "approval.pub").write_bytes(authority.public_key().public_bytes_raw())
    issuer = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    numbers = issuer.public_key().public_numbers()
    jwk = dict(kty="RSA", kid="fixture", e=encode(numbers.e.to_bytes(3, "big")),
               n=encode(numbers.n.to_bytes(256, "big")))
    (tmp_path / "github-jwks.json").write_text(json.dumps({"keys": [jwk]}))
    now = int(time.time())
    writer = adapter.writer
    claims = dict(json.loads(writer.PROFILE.read_text())["trigger"], sha="a" * 40, workflow_sha="a" * 40,
                  run_id="1", run_attempt="1", iat=now, exp=now + 300, nbf=now - 1)
    receipt = str(uuid.uuid4())
    grant = dict(receipt=receipt, authority="bounded-cloud-ssa", identity="siren-payment-credential-writer",
                 profile=writer.PROFILE_DIGEST, admission_ready=True, exclusive_identity=True,
                 source=claims["repository"] + "/" + claims["environment"], cluster="re8ch", namespace="payments",
                 target="siren-stripe-live", uid=str(uuid.uuid4()), resource_version="42", revision=claims["sha"],
                 run_id="1", run_attempt="1", issued=now, expires=now + 120)
    transport = MagicMock()
    monkeypatch.setattr(writer.http.client, "HTTPSConnection", transport)
    monkeypatch.setattr(writer.ssl, "SSLContext", MagicMock())
    conn = transport.return_value.__enter__.return_value
    conn.getresponse.return_value.__enter__.return_value.status = 200

    def submit(*, change_grant=None, change_claims=None, tamper=None, prepare=None):
        header = encode(b'{"alg":"RS256","kid":"fixture"}')
        body = encode(json.dumps({**claims, **(change_claims or {})}).encode())
        token = header + "." + body
        signature = issuer.sign(token.encode(), padding.PKCS1v15(), hashes.SHA256())
        inputs = {"SIREN_" + name: b"synthetic" for name in writer.KEYS[grant["target"]]}
        versions = {k: hashlib.sha256(v).hexdigest() for k, v in inputs.items()}
        signed = json.dumps({**grant, "versions": versions, **(change_grant or {})}).encode()
        args = dict(inputs=inputs, signed=signed, signature=authority.sign(signed),
                    oidc=token + "." + encode(signature))
        if prepare is not None:
            observations = {k: grant[k] for k in ("target", "uid", "resource_version",
                                                   "admission_ready", "exclusive_identity")}
            signed = adapter.approval_request(oidc=args["oidc"], inputs=inputs,
                                              **{**observations, **prepare})
            assert b"synthetic" not in signed and b"claims" not in signed
            request = json.loads(signed)
            assert request["expires"] <= min(request["issued"] + 300, claims["exp"])
            assert not conn.request.called
            return adapter.deliver(request["receipt"], inputs=inputs, oidc=args["oidc"],
                                   signed=signed, signature=authority.sign(signed))
        if tamper:
            tamper(args)
        return adapter.deliver(receipt, **args)

    return submit, conn, adapter, grant


@pytest.mark.parametrize("target", ["siren-stripe-live", "siren-paypal-live"])
def test_single_use_both_targets(custody, target):
    submit, conn, adapter, grant = custody
    grant["target"] = target
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: submit(), range(2))) == ["accepted", "rejected"]
    args = conn.request.call_args.args
    assert args[0] == "PATCH" and target in args[1]
    assert args[3]["Authorization"] == "Bearer isolated-fixture"
    assert set(json.loads(args[2])["data"]) == set(adapter.writer.KEYS[target])
    assert conn.request.call_count == 1


def test_invalid_approvals_cannot_spend(custody, capsys):
    submit, conn, adapter, grant = custody
    for change in ({"revision": "b" * 40}, {"admission_ready": False}, {"exclusive_identity": False},
                   {"namespace": "default"}, {"source": "other"}, {"versions": {}}, {"expires": 1}):
        assert submit(change_grant=change) == "rejected"
    for change in ({"run_id": "2"}, {"workflow_sha": "b" * 40}, {"aud": "wrong"}, {"exp": 1},
                   {"ref": "refs/heads/dev"}, {"environment": "qa"}, {"nbf": int(time.time()) + 1000}):
        assert submit(change_claims=change) == "rejected"
    for tamper in (lambda args: args.update(signature=b"bad"),
                   lambda args: args.update(oidc=args["oidc"] + "bad"),
                   lambda args: args["inputs"].update(SIREN_STRIPE_RESTRICTED_KEY=b"changed"),
                   lambda args: args["inputs"].update(EXTRA=b"extra")):
        assert submit(tamper=tamper) == "rejected"
    conn.request.assert_not_called()
    assert submit() == "accepted"
    assert capsys.readouterr() == ("", "")


def test_missing_ledger_and_uncertain_response(custody):
    submit, conn, adapter, grant = custody
    ledger = adapter.LEDGER
    ledger.rename(ledger.with_suffix(".bak"))
    assert submit() == "rejected"
    assert not ledger.exists()
    ledger.with_suffix(".bak").rename(ledger)
    conn.request.side_effect = TimeoutError()
    assert submit() == "unknown"
    assert submit() == "rejected"
    assert conn.request.call_count == 1


@pytest.mark.parametrize("target", ["siren-paypal-live", "siren-stripe-live"])
def test_private_request_requires_verified_observations(custody, target):
    submit, conn, adapter, grant = custody
    grant["target"] = target
    for change in ({"admission_ready": False}, {"exclusive_identity": False},
                   {"resource_version": "0"}, {"uid": "invalid"}):
        with pytest.raises(ValueError):
            submit(prepare=change)
    with pytest.raises(ValueError):
        submit(prepare={}, change_claims={"ref": "refs/heads/dev"})
    with pytest.raises(ValueError):
        submit(prepare={}, change_claims={"exp": 1})
    assert submit(prepare={}) == "accepted"
    assert conn.request.call_count == 1
