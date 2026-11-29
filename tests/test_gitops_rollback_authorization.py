import datetime as dt
import hashlib
import hmac
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/gitops-intent"))
from plan import canonical  # noqa: E402
from rollback_authorization import verify  # noqa: E402


NOW = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)

def D(char):
    return "sha256:" + char * 64
KEY = b"k" * 32


def authorization():
    value = {
        "apiVersion": "delivery.re8ch.com/gitops-rollback-authorization/v1alpha1",
        "authorizationId": "rba_" + "a" * 24,
        "sourceOperationId": "op_" + "b" * 24,
        "sourceSequence": 2,
        "receiptId": D("c"),
        "releaseId": "demo",
        "service": "demo",
        "environment": "sandbox",
        "clusterRef": "re8ch",
        "bindingDigest": "d" * 64,
        "bundleReference": "oci://ghcr.io/re8ch/demo",
        "artifactDigest": D("e"),
        "payloadDigest": D("f"),
        "inventoryDigest": D("1"),
        "approvalRef": "issue://3622/approved",
        "nonce": "2" * 48,
        "issuedAt": NOW.isoformat(),
        "expiresAt": (NOW + dt.timedelta(minutes=10)).isoformat(),
    }
    value["signature"] = (
        "hmac-sha256:" + hmac.new(KEY, canonical(value), hashlib.sha256).hexdigest()
    )
    return value


def state(value):
    accepted = {
        "schemaVersion": "delivery.re8ch.com/accepted-state/v1alpha1",
        "releaseId": "demo",
        "clusterRef": "re8ch",
        "clusterBindingDigest": "d" * 64,
        "lastOperationId": "00000000-0000-4000-8000-000000000002",
        "requestDigest": D("3"),
        "bundleReference": "oci://ghcr.io/re8ch/current",
        "payloadDigest": D("4"),
        "appliedDigest": D("5"),
        "inventoryDigest": D("6"),
        "inventory": ["core/ConfigMap/ns/demo"],
        "objectRefs": [
            {"apiVersion": "v1", "kind": "ConfigMap", "namespace": "ns", "name": "demo"}
        ],
        "history": [
            {
                "bundleReference": value["bundleReference"],
                "payloadDigest": value["payloadDigest"],
                "appliedDigest": value["artifactDigest"],
                "inventoryDigest": value["inventoryDigest"],
            }
        ],
        "sequence": 2,
        "updatedAt": NOW.isoformat(),
        "blocked": False,
    }
    return {"data": {"accepted-state.json": json.dumps(accepted)}}


def test_verifies_signature_current_binding_and_history():
    value = authorization()
    assert verify(value, KEY, state_configmap=state(value), now=NOW)[
        "artifactDigest"
    ] == D("e")


def test_rejects_tamper_stale_and_wrong_binding():
    value = authorization()
    value["artifactDigest"] = D("9")
    with pytest.raises(ValueError, match="signature"):
        verify(value, KEY, now=NOW)
    value = authorization()
    with pytest.raises(ValueError, match="stale"):
        verify(value, KEY, now=NOW + dt.timedelta(minutes=10))
    value = authorization()
    changed = state(value)
    body = json.loads(changed["data"]["accepted-state.json"])
    body["clusterBindingDigest"] = "9" * 64
    changed["data"]["accepted-state.json"] = json.dumps(body)
    with pytest.raises(ValueError, match="current cluster"):
        verify(value, KEY, state_configmap=changed, now=NOW)
