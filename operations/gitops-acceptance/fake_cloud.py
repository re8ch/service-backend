#!/usr/bin/env python3
"""Deterministic, local-only control-plane fixture for the GitOps CLI contract."""

import argparse
import datetime as dt
import hashlib
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


NOW = dt.datetime(2026, 11, 30, 8, 0, tzinfo=dt.timezone.utc)


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def identifier(prefix, value):
    return prefix + hashlib.sha256(canonical(value)).hexdigest()[:24]


class State:
    def __init__(self):
        self.plans = {}
        self.operations = {}
        self.apply_by_plan = {}
        self.healthy = {}
        self.mutations = 0
        self.sequence = 0

    def plan(self, body):
        declaration = body["declaration"]
        target = body["target"]
        if target != "re8ch/demo":
            raise ValueError("target is not authorized")
        if declaration.get("kind") == "Kustomization":
            annotations = declaration["metadata"]["annotations"]
            declaration = {
                "releaseId": annotations["delivery.re8ch.com/release-id"],
                "bundleDigest": annotations["delivery.re8ch.com/bundle-digest"],
                "revision": annotations["delivery.re8ch.com/revision"],
                "objects": [
                    "kustomize.toolkit.fluxcd.io/Kustomization/flux-system/"
                    + declaration["metadata"]["name"]
                ],
            }
        value = {
            "apiVersion": "gitops.re8ch.com/plan/v1alpha1",
            "releaseId": declaration["releaseId"],
            "target": target,
            "bundleDigest": declaration["bundleDigest"],
            "revision": declaration["revision"],
            "changes": [{"object": item, "action": "apply"} for item in declaration["objects"]],
            "expiresAt": "2026-11-30T08:15:00+00:00",
        }
        value["planId"] = identifier("plan_", value)
        self.plans[value["planId"]] = value
        return value

    def apply(self, body):
        plan_id = body["planId"]
        if plan_id in self.apply_by_plan:
            return self.operations[self.apply_by_plan[plan_id]]["view"]
        plan = self.plans.get(plan_id)
        if not plan:
            raise ValueError("plan is unknown or expired")
        self.mutations += 1
        self.sequence += 1
        operation_id = identifier("op_", {"planId": plan_id})
        view = self._operation(operation_id, plan["releaseId"], plan["target"], plan["bundleDigest"])
        self.operations[operation_id] = {"view": view, "polls": 0, "sequence": self.sequence}
        self.apply_by_plan[plan_id] = operation_id
        return view

    def rollback(self, body):
        if not body.get("approval"):
            raise ValueError("rollback approval is required")
        release_id, digest = body["releaseId"], body["digest"]
        if digest not in self.healthy.get(release_id, []):
            raise ValueError("rollback digest is not in healthy history")
        self.mutations += 1
        self.sequence += 1
        operation_id = identifier("op_", {"releaseId": release_id, "digest": digest, "sequence": self.sequence})
        view = self._operation(operation_id, release_id, "re8ch/demo", digest)
        view["action"] = "rollback"
        self.operations[operation_id] = {"view": view, "polls": 0, "sequence": self.sequence}
        return view

    def _operation(self, operation_id, release_id, target, digest):
        return {
            "apiVersion": "gitops.re8ch.com/operation/v1alpha1",
            "operationId": operation_id,
            "releaseId": release_id,
            "target": target,
            "requestedDigest": digest,
            "phase": "accepted",
        }

    def status(self, operation_id):
        record = self.operations.get(operation_id)
        if not record:
            raise ValueError("operation is unknown")
        phases = ("accepted", "applied", "healthy", "succeeded")
        phase = phases[min(record["polls"], len(phases) - 1)]
        record["polls"] += 1
        view = dict(record["view"], phase=phase)
        view["elapsedMilliseconds"] = (0, 1200, 2500, 3200)[phases.index(phase)]
        if phase in {"healthy", "succeeded"}:
            digest = view["requestedDigest"]
            history = self.healthy.setdefault(view["releaseId"], [])
            if digest not in history:
                history.append(digest)
            view["receipt"] = {
                "source": "cluster",
                "clusterRef": view["target"].split("/", 1)[0],
                "operationId": operation_id,
                "observedDigest": digest,
                "sequence": record["sequence"],
                "observedAt": NOW.isoformat(),
                "health": "healthy",
            }
        if phase == "succeeded":
            view["functional"] = {
                "status": "passed",
                "probe": "http/demo/ready",
                "observedAt": NOW.isoformat(),
            }
        return view


class Handler(BaseHTTPRequestHandler):
    server_version = "gitops-acceptance"

    def log_message(self, _format, *_args):
        return

    def respond(self, status, value):
        payload = canonical(value)
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def body(self):
        length = int(self.headers.get("Content-Length", "0"))
        return json.loads(self.rfile.read(length) or b"{}")

    def do_GET(self):
        try:
            if self.path == "/debug/state":
                self.respond(200, {"deliveryMutations": self.server.state.mutations})
            elif self.path.startswith("/operations/"):
                self.respond(200, self.server.state.status(self.path.rsplit("/", 1)[-1]))
            else:
                self.respond(404, {"error": "not found"})
        except (KeyError, ValueError) as error:
            self.respond(400, {"error": str(error)})

    def do_POST(self):
        try:
            routes = {
                "/plans": self.server.state.plan,
                "/operations": self.server.state.apply,
                "/rollbacks": self.server.state.rollback,
            }
            if self.path not in routes:
                self.respond(404, {"error": "not found"})
                return
            self.respond(200, routes[self.path](self.body()))
        except (KeyError, ValueError, json.JSONDecodeError) as error:
            self.respond(400, {"error": str(error)})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--ready-file", type=Path, required=True)
    args = parser.parse_args()
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.state = State()
    args.ready_file.write_text(json.dumps({"url": f"http://127.0.0.1:{server.server_port}"}))
    server.serve_forever()


if __name__ == "__main__":
    main()
