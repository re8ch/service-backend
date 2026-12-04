#!/usr/bin/env python3
"""Checkout-free client for the authenticated GitOps cloud intent API."""
from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.error
import urllib.request


# Only protocol-owned machine codes may cross an error boundary. Free-form
# upstream messages can contain authorization headers or private diagnostics.
ERROR_CODES = frozenset({
    "not_found", "unauthenticated", "authorization_denied", "transaction_not_resumable",
    "transaction_store_unavailable", "transaction_backend_unavailable",
    "transaction_observer_unavailable", "transaction_consumer_unavailable",
    "workflow_authentication_required", "invalid_transaction_body_size",
})


class CloudRequestError(ValueError):
    def __init__(self, status, code=None):
        self.http_status, self.code = status, code
        message = "cloud request rejected (HTTP " + str(status) + ")"
        if code:
            message += ": " + code
        self.guidance = ("Run transaction status to inspect stages, blockers and timings before retrying; "
                         "partial or unknown outcomes must not be blindly retried." if status == 409 else
                         "Verify identity and target, then inspect operation status.")
        super().__init__(message)


def call(method: str, path: str, body: dict | None = None) -> dict:
    base = os.environ.get("GITOPS_CLOUD_URL", "").rstrip("/")
    token = os.environ.get("GITOPS_TOKEN", "")
    if not base or not token:
        raise ValueError("GITOPS_CLOUD_URL and short-lived GITOPS_TOKEN are required")
    request = urllib.request.Request(
        base + path, method=method, data=None if body is None else json.dumps(body).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
    )
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
        with opener.open(request, timeout=15) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        code = None
        try:
            raw = error.read(65537)
            body = json.loads(raw) if len(raw) <= 65536 else None
            candidate = body.get("error") if isinstance(body, dict) else None
            if isinstance(candidate, str) and candidate in ERROR_CODES:
                code = candidate
        except (ValueError, OSError):
            pass
        raise CloudRequestError(error.code, code) from None
    except (urllib.error.URLError, OSError):
        raise ValueError("cloud request unavailable; inspect transaction status before retrying") from None


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("cloud redirect rejected")


def build_parser():
    parser = argparse.ArgumentParser(prog="gitops")
    commands = parser.add_subparsers(dest="command", required=True)
    apply = commands.add_parser("apply")
    apply.add_argument("--plan", required=True)
    apply.add_argument("--digest", required=True)
    apply.add_argument("--idempotency-key", required=True)
    status = commands.add_parser("status")
    status.add_argument("operation_id")
    rollback = commands.add_parser("rollback")
    rollback.add_argument("operation_id")
    rollback.add_argument("--receipt", required=True)
    rollback.add_argument("--approval", required=True)
    rollback.add_argument("--idempotency-key", required=True)
    transaction = commands.add_parser("transaction")
    actions = transaction.add_subparsers(dest="transaction_action", required=True)
    transaction_status = actions.add_parser("status")
    transaction_status.add_argument("transaction_id")
    resume = actions.add_parser("resume")
    resume.add_argument("transaction_id")
    resume.add_argument("--digest", required=True)
    resume.add_argument("--idempotency-key", required=True)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        if args.command == "apply":
            result = call("POST", "/v1/gitops/operations", {
                "apiVersion": "delivery.re8ch.com/gitops-apply-request/v1alpha1",
                "planId": args.plan, "planDigest": args.digest, "idempotencyKey": args.idempotency_key,
            })
        elif args.command == "status":
            result = call("GET", "/v1/gitops/operations/" + args.operation_id)
        elif args.command == "transaction":
            path = "/v1/gitops/transactions/" + urllib.parse.quote(args.transaction_id, safe="")
            if args.transaction_action == "status":
                result = call("GET", path)
            else:
                result = call("POST", path + "/resume", {
                    "transactionDigest": args.digest, "idempotencyKey": args.idempotency_key,
                })
        else:
            result = call("POST", "/v1/gitops/rollbacks", {
                "apiVersion": "delivery.re8ch.com/gitops-rollback-request/v1alpha1",
                "sourceOperationId": args.operation_id, "receiptId": args.receipt,
                "approvalRef": args.approval, "idempotencyKey": args.idempotency_key,
            })
    except ValueError as error:
        failure = {"error": str(error), "guidance": getattr(error, "guidance",
                   "Re-plan, verify the target, and inspect operation status.")}
        if isinstance(error, CloudRequestError):
            failure["httpStatus"] = error.http_status
            if error.code:
                failure["code"] = error.code
        print(json.dumps(failure, sort_keys=True), file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
