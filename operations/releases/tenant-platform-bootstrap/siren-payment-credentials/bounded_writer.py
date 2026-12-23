"""Internal SSA primitive. No CLI, inbound endpoint, or default authorization."""

import base64
import hashlib
import http.client
import json
import re
import ssl
import time
import uuid
from pathlib import Path
from typing import Protocol


PROFILE = Path(__file__).with_name("permission-proposal.json")
PROFILE_DIGEST = "5052074207c13b4862e80ae0747da18ff576db2a1c94b73dfec36bc3e6ecb1d2"
KEYS = {
    "siren-stripe-live": ("STRIPE_RESTRICTED_KEY", "STRIPE_SIGNING_SECRET", "USAGE_STRIPE_SIGNING_SECRET"),
    "siren-paypal-live": ("PAYPAL_CLIENT_ID", "PAYPAL_CLIENT_SECRET", "PAYPAL_APP_ID",
                          "PAYPAL_MERCHANT", "PAYPAL_WEBHOOK_ID", "USAGE_PAYPAL_WEBHOOK_ID"),
}
METADATA = "application/json;as=PartialObjectMetadata;g=meta.k8s.io;v=v1"


class IsolatedBootstrap(Protocol):
    """Trusted executor adapter. Never deserialize an adapter from job input."""

    def consume(self, receipt_id: str, profile_digest: str) -> dict:
        """Verify OIDC, signed approval and admission readiness, then atomically spend once."""
        ...

    def material(self, receipt_id: str, names: tuple[str, ...]) -> dict[str, bytes]:
        """Return only version-bound protected Environment inputs for the spent receipt."""
        ...

    def writer_token(self, receipt_id: str) -> str:
        """Short-lived isolated writer token, never the supplier's OIDC token."""
        ...


def _approved(grant, trigger, now):
    claims = grant["claims"]
    return (
        grant["authority"] == "bounded-cloud-ssa"
        and grant["identity"] == "siren-payment-credential-writer"
        and grant["profile"] == PROFILE_DIGEST
        and grant["admission_ready"] is True
        and grant["cluster"] == "re8ch"
        and grant["namespace"] == "payments"
        and grant["target"] in KEYS
        and str(uuid.UUID(grant["uid"])) == grant["uid"]
        and re.fullmatch(r"[1-9][0-9]*", grant["resource_version"])
        and all(claims.get(k) == v for k, v in trigger.items())
        and re.fullmatch(r"[0-9a-f]{40}", grant["revision"])
        and grant["revision"] == claims["sha"]
        and grant["run_id"] == claims["run_id"]
        and grant["run_attempt"] == claims["run_attempt"]
        and claims["iat"] <= now < claims["exp"]
        and grant["issued"] <= now < grant["expires"] <= grant["issued"] + 300
    )


def apply_once(bootstrap: IsolatedBootstrap, receipt_id: str) -> str:
    """One existing object per independently approved receipt. No retries."""
    submitted = False
    try:
        if str(uuid.UUID(receipt_id)) != receipt_id:
            return "rejected"
        raw = PROFILE.read_bytes()
        if hashlib.sha256(raw).hexdigest() != PROFILE_DIGEST:
            return "rejected"
        trigger = json.loads(raw)["trigger"]
        grant = bootstrap.consume(receipt_id, PROFILE_DIGEST)
        if grant["receipt"] != receipt_id or not _approved(grant, trigger, time.time()):
            return "rejected"

        target = grant["target"]
        names = tuple("SIREN_" + key for key in KEYS[target])
        values = bootstrap.material(receipt_id, names)
        if set(values) != set(names) or not all(
            type(v) is bytes and 0 < len(v) <= 4096 and v.strip() == v and b"\x00" not in v
            for v in values.values()
        ):
            return "rejected"
        body = json.dumps({
            "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
            "metadata": {"name": target, "namespace": "payments", "uid": grant["uid"],
                         "resourceVersion": grant["resource_version"]},
            "data": {k: base64.b64encode(values["SIREN_" + k]).decode("ascii") for k in KEYS[target]},
        }).encode()
        token = bootstrap.writer_token(receipt_id)
        if not token or not re.fullmatch(r"[A-Za-z0-9._-]+", token):
            return "rejected"
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.load_verify_locations("/var/run/secrets/kubernetes.io/serviceaccount/ca.crt")
        path = (f"/api/v1/namespaces/payments/secrets/{target}"
                "?fieldManager=bounded-cloud-ssa-siren-payment-credentials&fieldValidation=Strict")
        # No environment proxy, redirects, retries, GET, response body or debug output.
        with http.client.HTTPSConnection("kubernetes.default.svc", timeout=10, context=context) as conn:
            conn.set_debuglevel(0)
            conn.connect()
            if not _approved(grant, trigger, time.time()):
                return "rejected"
            submitted = True
            conn.request("PATCH", path, body, {
                "Authorization": "Bearer " + token,
                "Content-Type": "application/apply-patch+yaml", "Accept": METADATA,
            })
            with conn.getresponse() as response:
                if response.status == 200:
                    return "accepted"
                if response.status in (400, 401, 403, 404, 409, 415, 422):
                    return "rejected"
    except Exception:
        # A transport or adapter exception may contain sensitive request bytes.
        return "unknown" if submitted else "rejected"
    return "unknown"
