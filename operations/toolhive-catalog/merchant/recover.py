"""Read a single existing rollout receipt. Only resume can submit a private deployment."""
import argparse
import http.client
import json
from pathlib import Path
import sys
import time

import auth
import register
import rollout
import workload


def status(call, plan, image):
    ident = plan["getWorkloadStatus"]
    try:
        live = call("/workloads/status", ident)
    except register.CatalogError as exc:
        if exc.status == 404 and exc.reason == "deployment not found":
            return "absent"
        raise
    expected = dict(ident, name=plan["workloadName"], revision=dict(image=image, port=workload.PORT),
                    paused=False, pauseRequested=False)
    if any(live.get(k) != v for k, v in expected.items()):
        raise ValueError("workload conflict or paused")
    return "ready" if live.get("ready") is True else "pending"


def run(call, slot, source, directory, resume=False, confirmed_conflict=None, timeout=300, delay=10):
    plan = register.plan(slot)
    path = rollout.receipt_path(directory, slot, workload.build_request(slot, source))
    with rollout.locked(directory):
        row = json.loads(path.read_bytes())
        op, image = row["operationId"], row["imageRef"]
        actor = register.manager(call)
        result = workload.run(call, slot, "get", operation=op)
        if result.get("state") != "Ready" or result["imageRef"] != image:
            raise ValueError("build differs from receipt")
        state = status(call, plan, image)
        rollout.report(slot, state, operationId=op)
        if not resume:
            return state
        if state == "absent":
            # Old receipts lack a response code. Require specific acknowledgment
            # of the previous conflict, never replay a lost recovery response.
            if row.get("deploymentRequested") and (
                    row.get("recoveryState") not in (None, "conflict") or confirmed_conflict != op):
                raise ValueError("unverified previous deployment")

            def tracked(endpoint, body=None):
                if endpoint == "/workloads/deploy":
                    if actor != register.manager(call) or status(call, plan, image) != "absent":
                        raise ValueError("workload or operator changed")
                    row.update(deploymentRequested=True, recoveryState="unknown")
                    rollout.save(path, row)
                    try:
                        return call(endpoint, body)
                    except register.CatalogError as exc:
                        if exc.status == 409:
                            row["recoveryState"] = "conflict"
                            rollout.save(path, row)
                        raise
                return call(endpoint, body)

            workload.run(tracked, slot, "deploy", operation=op, expected_image=image)
            row["recoveryState"] = "accepted"
            rollout.save(path, row)
        end = time.monotonic() + timeout
        while state != "ready":
            state = status(call, plan, image)
            if state != "ready":
                if time.monotonic() >= end:
                    raise TimeoutError
                time.sleep(delay)
        if actor != register.manager(call):
            raise ValueError("operator changed")
        rollout.report(slot, "workload-ready", name=plan["workloadName"], imageRef=image)
        return state


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inspect", "resume"))
    parser.add_argument("--account", choices=register.SLOTS, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--receipts", type=Path, default=Path.home()/".local/state/re8ch/merchant-5970")
    parser.add_argument("--confirmed-409", help="previously rejected operation ID")
    args = parser.parse_args()
    try:
        run(register.api(auth.login()), args.account, args.source, args.receipts,
            args.action == "resume", args.confirmed_409)
    except (auth.AuthError, register.CatalogError) as exc:
        sys.exit(str(exc))
    except (ValueError, TypeError, KeyError, AttributeError, OSError, http.client.HTTPException):
        sys.exit("Unverified receipt, operator or workload. Inspect before retrying.")


if __name__ == "__main__":
    main()
