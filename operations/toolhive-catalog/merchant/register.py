"""Prepare and verify the two independent re8ch merchant Catalog services.

Offline by default. For check/register/verify, use PG Identity
public-client authorization with PKCE in Chrome.
Registration creates paused drafts only. No prices, routes, or grants change.
"""
import argparse
import hashlib
import http.client
import json
import re
import sys
import uuid

import auth

HOST = auth.HOST
ROOT = "/catalog/v1"
ORG = "re8ch"
NAMESPACE = "re8ch-default"
SLOTS = ("a", "b")
ACTIONS = ("observe", "home", "open")


class CatalogError(ValueError):
    def __init__(self, path, status, raw):
        self.status = status
        self.reason = None
        try:
            reason = json.loads(raw).get("error")
        except (ValueError, AttributeError, RecursionError):
            reason = None
        if isinstance(reason, str) and reason in {
            "deployment not found", "registered service not found",
            "expected one verified pull robot for image project",
            "shared projection not confirmed", "tenant operation rejected",
            "workload belongs to a different service", "use update for existing deployment",
            "deployment has drifted from the registered workload",
            "image does not belong to the requested service", "unexpected replica count",
            "resume workload before changing revision or exposure", "invalid rollback history",
        }:
            self.reason = reason
        message = f"{path.split('?')[0]} returned HTTP {status}"
        super().__init__(message + (f" ({self.reason})" if self.reason else ""))


def draft(slot):
    if slot not in SLOTS:
        raise ValueError("unknown workspace")
    return {
        "serviceRef": f"re8ch/merchant/merchant-{slot}",
        "name": f"Merchant {slot.upper()}",
        "description": f"Private Stagehand workspace {slot.upper()} for the re8ch organization.",
        "endpointRef": f"service://re8ch/merchant-{slot}",
        "pricingMode": "fixed",
    }


def plan(slot):
    body = draft(slot)
    ref = body["serviceRef"]
    name = "catalog-" + hashlib.sha256(ref.encode()).hexdigest()[:24]
    return {
        "registerService": body,
        "getWorkloadStatus": {"serviceRef": ref, "namespace": NAMESPACE},
        "workloadName": name,
        "nativeOrigin": f"https://re8ch-{name}.apps.re8ch.com",
        "toolRef": f"tool://re8ch/merchant-{slot}",
        "scopes": [f"merchant.{slot}.{action}" for action in ACTIONS],
    }


def api(token):
    if not 1 <= len(token) <= 16384 or not all(32 < b < 127 for b in token):
        raise ValueError("invalid credential format")

    def call(path, body=None):
        if (path, body is not None) not in {
            ("/context", False), ("/services", False), ("/services", True),
            ("/workloads/status", True), ("/workloads/deploy", True), ("/builds", True),
        } and not (body is None and re.fullmatch(
            r"/builds/op_[a-f0-9]{32}\?serviceRef=re8ch%2Fmerchant%2Fmerchant-[ab]", path
        )):
            raise ValueError("unsupported operation")
        if body is not None and body.get("serviceRef") not in [draft(s)["serviceRef"] for s in SLOTS]:
            raise ValueError("unexpected service")
        if body is not None and body.get("namespace", NAMESPACE) != NAMESPACE:
            raise ValueError("unexpected namespace")
        client = http.client.HTTPSConnection(HOST, timeout=60)
        try:
            client.request("GET" if body is None else "POST", ROOT + path,
                           None if body is None else json.dumps(body),
                           {"Content-Type": "application/json", "Authorization": b"Bearer " + token})
            res = client.getresponse()
            if res.status not in (200, 201, 202):
                raise CatalogError(path, res.status, res.read(4096))
            raw = res.read(4194305)
            if len(raw) > 4194304:
                raise ValueError("oversize response")
            return json.loads(raw)
        finally:
            client.close()
    return call


def manager(call):
    context = call("/context")
    members = [m for m in context["memberships"] if m["tenantRef"] == ORG]
    if (context["activeTenantRef"] != ORG or len(members) != 1 or
            members[0]["role"] != "admin" or members[0]["status"] != "active" or
            uuid.UUID(context["userId"]).int == 0):
        raise ValueError("active re8ch manager required")
    return context["userId"]


def existing(call, body):
    rows = [row for row in call("/services")["items"]
            if row["service_ref"] == body["serviceRef"]]
    if not rows:
        return False
    expected = {
        "owner_tenant_ref": ORG, "service_kind": "software", "lifecycle": "paused",
        "endpoint_ref": body["endpointRef"], "name": body["name"],
        "description": body["description"], "pricing_mode": body["pricingMode"],
    }
    if (len(rows) != 1 or rows[0].get("can_manage") is not True or
            any(rows[0].get(k) != v for k, v in expected.items())):
        raise ValueError("existing registration differs from the requested draft")
    return True


def run(call, action, slots):
    subject = manager(call)
    found = {slot: existing(call, draft(slot)) for slot in slots}
    for slot in slots:
        item = plan(slot)
        body = item["registerService"]
        if action == "register" and not found[slot]:
            if manager(call) != subject:
                raise ValueError("identity changed during registration")
            try:
                call("/services", body)
            except (OSError, http.client.HTTPException, ValueError):
                # An uncertain persistence result is never an instruction to retry.
                if manager(call) != subject or not existing(call, body):
                    raise
        if manager(call) != subject:
            raise ValueError("identity changed during readback")
        present = existing(call, body)
        if action != "check" and not present:
            raise ValueError("draft not verified")
        result = {"serviceRef": body["serviceRef"], "draftVerified": present}
        if action == "verify":
            status = call("/workloads/status", item["getWorkloadStatus"])
            if (status.get("serviceRef") != body["serviceRef"] or status.get("name") != item["workloadName"]
                    or status.get("namespace") != NAMESPACE or status.get("ready") is not True):
                raise ValueError("workload identity or readiness mismatch")
            result["workloadReady"] = True
        yield result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["plan", "check", "register", "verify"])
    parser.add_argument("--account", choices=SLOTS)
    args = parser.parse_args()
    slots = (args.account,) if args.account else SLOTS
    if args.action == "plan":
        print(json.dumps([plan(slot) for slot in slots], indent=2))
        return
    try:
        for result in run(api(auth.login()), args.action, slots):
            print(json.dumps(result), flush=True)
    except (auth.AuthError, CatalogError) as exc:
        sys.exit(str(exc))
    except (ValueError, KeyError, TypeError, AttributeError, OSError, http.client.HTTPException):
        sys.exit("Catalog operation unverified. Check identity and read back drafts before any retry.")


if __name__ == "__main__":
    main()
