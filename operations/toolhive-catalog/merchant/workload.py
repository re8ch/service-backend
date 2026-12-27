"""BiziOps native HTTP entry only. No browser volumes, secrets, or public routes."""
import argparse
import hashlib
import http.client
import json
from pathlib import Path
import re
import sys
from urllib.parse import quote

import auth
import register

PORT = 8787
SOURCE = {
    "Dockerfile": "33a287cb1ba89f3c0157e9b6828fbf8abf9abb8da665b8cf539523ae7dbe7e35",
    "main.go": "a74a68aae396711f971572bf5de0089f081132165614428008a3710da5e39fb6",
}
BUILD_ID = re.compile(r"op_[a-f0-9]{32}")


def build_request(slot, directory):
    ref = register.draft(slot)["serviceRef"]
    files = {}
    for name, digest in SOURCE.items():
        path = Path(directory) / name
        raw = path.read_bytes()
        if path.is_symlink() or hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError("entry source differs from approved revision")
        files[name] = raw.decode("utf-8")
    files["Dockerfile"] = files["Dockerfile"].replace(
        "ARG WORKSPACE\n", f"ARG WORKSPACE={slot}\n", 1)
    if f"ARG WORKSPACE={slot}\n" not in files["Dockerfile"]:
        raise ValueError("workspace binding is missing")
    if len(json.dumps(files).encode()) > 65536:
        raise ValueError("inline build exceeds Catalog budget")
    return {"serviceRef": ref, "files": files}


def receipt(data, slot, requested=None):
    ref = register.draft(slot)["serviceRef"]
    op, state = data["operationId"], data["state"]
    if not BUILD_ID.fullmatch(op) or (requested and requested != op) or data["serviceRef"] != ref:
        raise ValueError("build receipt is for another operation or service")
    if state not in ("Pending", "Running", "Failed", "Cancelled", "Ready"):
        raise ValueError("unrecognized build state")
    result = {"serviceRef": ref, "operationId": op, "state": state}
    if state == "Ready":
        image = data["imageRef"]
        path = re.escape(ref.split("/", 1)[1])
        if not re.fullmatch(
            rf"(?:registry\.re8ch\.com/[a-z0-9][a-z0-9._-]*/{path}|"
            rf"workload-images\.service\.re8ch\.com/re8ch/workloads/{re.escape(ref)})"
            r"@sha256:[a-f0-9]{64}", image
        ):
            raise ValueError("expected immutable workspace image")
        result["imageRef"] = image
    return result


def run(call, slot, action, source=None, operation=None, expected_image=None):
    plan = register.plan(slot)
    ident = plan["getWorkloadStatus"]
    ref = ident["serviceRef"]
    if action not in ("build", "get", "deploy"):
        raise ValueError("unsupported operation")
    subject = register.manager(call)
    if not all(register.existing(call, register.draft(s)) for s in register.SLOTS):
        raise ValueError("both drafts must be verified")
    if action == "build":
        body = build_request(slot, source)
        if subject != register.manager(call):
            raise ValueError("subject changed")
        return receipt(call("/builds", body), slot)
    if not operation or not BUILD_ID.fullmatch(operation):
        raise ValueError("expected Catalog build ID")
    result = receipt(call(f"/builds/{operation}?serviceRef={quote(ref, safe='')}"), slot, operation)
    if action == "get":
        return result
    if result["state"] != "Ready" or expected_image != result["imageRef"]:
        raise ValueError("deploy requires an exact Ready build and expected image")
    if subject != register.manager(call):
        raise ValueError("subject changed")
    response = call("/workloads/deploy", dict(ident, runtime="native", port=PORT, image=expected_image))
    expected = dict(ident, name=plan["workloadName"], revision={"image": expected_image, "port": PORT})
    if any(response.get(k) != v for k, v in expected.items()):
        raise ValueError("deployment receipt mismatch")
    # A 202 response confirms intent only. Readiness is verified separately.
    return dict(result, deployment=plan["workloadName"], rollout="submitted")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("plan", "build", "get", "deploy"))
    p.add_argument("--account", choices=register.SLOTS, required=True)
    p.add_argument("--source", type=Path)
    p.add_argument("--operation")
    p.add_argument("--expected-image")
    a = p.parse_args()
    if a.action in ("plan", "build") and not a.source:
        p.error("--source must name the reviewed runtime/merchant-entry directory")
    if a.action in ("get", "deploy") and not a.operation:
        p.error("--operation is required")
    if a.action == "deploy" and not a.expected_image:
        p.error("--expected-image is required")
    try:
        if a.action == "plan":
            body = build_request(a.account, a.source)
            result = {"serviceRef": body["serviceRef"], "port": PORT,
                      "workloadName": register.plan(a.account)["workloadName"],
                      "files": {n: hashlib.sha256(v.encode()).hexdigest() for n, v in body["files"].items()}}
        else:
            result = run(register.api(auth.login()), a.account, a.action, a.source,
                         a.operation, a.expected_image)
        print(json.dumps(result))
    except (auth.AuthError, ValueError, TypeError, KeyError, AttributeError, OSError, http.client.HTTPException):
        sys.exit("Catalog result unverified. Read the existing operation before retrying.")


if __name__ == "__main__":
    main()
