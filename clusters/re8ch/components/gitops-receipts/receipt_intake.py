#!/usr/bin/env python3
"""OIDC TokenReview boundary and persistent idempotent receipt intake."""
import datetime as dt
import hashlib
import http.server
import json
import os
import re
import sqlite3
import ssl
import urllib.error
import urllib.request
import uuid
from pathlib import Path

AUDIENCE = "https://receipts.tools.re8ch.com/v1/intake"
API = "https://kubernetes.default.svc"
CA = "/var/run/secrets/kubernetes.io/serviceaccount/ca.crt"
TOKEN = "/var/run/secrets/kubernetes.io/serviceaccount/token"
DATABASE = "/var/lib/receipt-intake/receipts.sqlite"
SUBJECT = "system:serviceaccount:gitops-events:receipt-agent"
MAX_BODY = 64 * 1024

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()

def exact(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise ValueError("invalid receipt object shape")

def timestamp(value):
    if not isinstance(value, str):
        raise ValueError("invalid timestamp")
    dt.datetime.fromisoformat(value.replace("Z", "+00:00"))

def validate(receipt):
    exact(receipt, {"apiVersion", "receiptId", "cluster", "release", "result", "artifact", "source", "observedAt"})
    if receipt["apiVersion"] != "delivery.re8ch.com/cluster-receipt/v1alpha1":
        raise ValueError("invalid receipt apiVersion")
    digest = re.compile(r"^sha256:[0-9a-f]{64}$").fullmatch
    exact(receipt["cluster"], {"ref", "bindingDigest"})
    if (not isinstance(receipt["cluster"]["ref"], str) or not receipt["cluster"]["ref"]
            or not re.fullmatch(r"[0-9a-f]{64}", receipt["cluster"]["bindingDigest"])):
        raise ValueError("invalid cluster binding")
    exact(receipt["release"], {"id", "sequence", "operationId"})
    release = receipt["release"]
    if (not re.fullmatch(r"[a-z0-9]([-a-z0-9]*[a-z0-9])?", release["id"])
            or len(release["id"]) > 63 or type(release["sequence"]) is not int
            or release["sequence"] < 1):
        raise ValueError("invalid release")
    uuid.UUID(release["operationId"])
    exact(receipt["result"], {"outcome", "health", "startedAt", "finishedAt"})
    result = receipt["result"]
    if result["outcome"] not in {"applied", "healthy", "degraded", "rejected", "rolled-back", "rollback-failed", "failed"}:
        raise ValueError("invalid outcome")
    if set(result["health"]) not in ({"status"}, {"status", "reason"}) or result["health"]["status"] not in {"healthy", "degraded", "unhealthy", "unknown"}:
        raise ValueError("invalid health")
    if "reason" in result["health"] and (not isinstance(result["health"]["reason"], str) or len(result["health"]["reason"]) > 512):
        raise ValueError("invalid health reason")
    timestamp(result["startedAt"])
    timestamp(result["finishedAt"])
    exact(receipt["artifact"], {"bundleReference", "requestDigest", "payloadDigest", "appliedDigest", "observedDigest", "inventoryDigest"})
    artifact = receipt["artifact"]
    if not isinstance(artifact["bundleReference"], str) or not artifact["bundleReference"].startswith("oci://"):
        raise ValueError("invalid artifact")
    for key in ("requestDigest", "payloadDigest", "appliedDigest", "inventoryDigest"):
        if not isinstance(artifact[key], str) or not digest(artifact[key]):
            raise ValueError("invalid artifact digest")
    if artifact["observedDigest"] is not None and (not isinstance(artifact["observedDigest"], str) or not digest(artifact["observedDigest"])):
        raise ValueError("invalid observed digest")
    exact(receipt["source"], {"namespace", "name", "uid", "resourceVersion"})
    source = receipt["source"]
    if not all(isinstance(source[key], str) and source[key] for key in ("namespace", "name")):
        raise ValueError("invalid source")
    uuid.UUID(source["uid"])
    if not re.fullmatch(r"[1-9][0-9]*", source["resourceVersion"]):
        raise ValueError("invalid source resourceVersion")
    timestamp(receipt["observedAt"])
    if not isinstance(receipt["receiptId"], str) or not digest(receipt["receiptId"]):
        raise ValueError("invalid receipt id")

class Intake:
    def __init__(self):
        Path(DATABASE).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(DATABASE) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS identity (subject TEXT PRIMARY KEY, uid TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS receipts (receipt_id TEXT PRIMARY KEY, body_digest TEXT NOT NULL, cluster_ref TEXT NOT NULL, binding_digest TEXT NOT NULL, release_id TEXT NOT NULL, sequence INTEGER NOT NULL, accepted_at TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS projection (cluster_ref TEXT NOT NULL, binding_digest TEXT NOT NULL, release_id TEXT NOT NULL, sequence INTEGER NOT NULL, receipt_id TEXT NOT NULL, PRIMARY KEY(cluster_ref,binding_digest,release_id))")

    def review(self, bearer):
        body = canonical({"apiVersion": "authentication.k8s.io/v1", "kind": "TokenReview",
                          "spec": {"token": bearer, "audiences": [AUDIENCE]}})
        request = urllib.request.Request(API + "/apis/authentication.k8s.io/v1/tokenreviews",
            data=body, headers={"Authorization": "Bearer " + Path(TOKEN).read_text().strip(),
                                "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=10,
                context=ssl.create_default_context(cafile=CA)) as response:
            status = json.load(response).get("status", {})
        if (not status.get("authenticated") or status.get("user", {}).get("username") != SUBJECT
                or status.get("audiences") != [AUDIENCE] or not status.get("user", {}).get("uid")):
            raise PermissionError("unregistered receipt identity")
        uid = status["user"]["uid"]
        with sqlite3.connect(DATABASE) as db:
            row = db.execute("SELECT uid FROM identity WHERE subject=?", (SUBJECT,)).fetchone()
            if row and row[0] != uid:
                raise PermissionError("receipt ServiceAccount identity was replaced")
            db.execute("INSERT OR IGNORE INTO identity VALUES (?,?)", (SUBJECT, uid))
            pinned = db.execute("SELECT uid FROM identity WHERE subject=?", (SUBJECT,)).fetchone()
            if not pinned or pinned[0] != uid:
                raise PermissionError("receipt ServiceAccount identity was replaced")

    def accept(self, receipt):
        validate(receipt)
        unsigned = {key: value for key, value in receipt.items() if key != "receiptId"}
        expected = "sha256:" + hashlib.sha256(canonical(unsigned)).hexdigest()
        if receipt["receiptId"] != expected:
            raise ValueError("receipt digest mismatch")
        cluster = receipt["cluster"]
        if cluster != {"ref": os.environ["CLUSTER_REF"],
                       "bindingDigest": os.environ["CLUSTER_BINDING_DIGEST"]}:
            raise PermissionError("authenticated identity does not match receipt target")
        release = receipt["release"]
        body_digest = hashlib.sha256(canonical(receipt)).hexdigest()
        accepted_at = dt.datetime.now(dt.timezone.utc).isoformat()
        with sqlite3.connect(DATABASE, isolation_level="IMMEDIATE") as db:
            row = db.execute("SELECT body_digest FROM receipts WHERE receipt_id=?",
                             (receipt["receiptId"],)).fetchone()
            if row and row[0] != body_digest:
                raise RuntimeError("receipt id collision")
            disposition = "duplicate" if row else "accepted"
            if not row:
                db.execute("INSERT INTO receipts VALUES (?,?,?,?,?,?,?)", (
                    receipt["receiptId"], body_digest, cluster["ref"], cluster["bindingDigest"],
                    release["id"], release["sequence"], accepted_at))
            current = db.execute("SELECT sequence FROM projection WHERE cluster_ref=? AND binding_digest=? AND release_id=?",
                                 (cluster["ref"], cluster["bindingDigest"], release["id"])).fetchone()
            if not current or release["sequence"] > current[0]:
                db.execute("INSERT OR REPLACE INTO projection VALUES (?,?,?,?,?)", (
                    cluster["ref"], cluster["bindingDigest"], release["id"],
                    release["sequence"], receipt["receiptId"]))
            sequence = db.execute("SELECT COUNT(*) FROM receipts").fetchone()[0]
        return disposition, {"apiVersion": "delivery.re8ch.com/cluster-receipt-ack/v1alpha1",
            "receiptId": receipt["receiptId"], "disposition": disposition,
            "acceptedAt": accepted_at, "cloudSequence": sequence}

INTAKE = Intake()

class Handler(http.server.BaseHTTPRequestHandler):
    def reply(self, status, value):
        payload = canonical(value) + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
    def do_GET(self):
        self.reply(200, {"status": "ok"}) if self.path in {"/healthz", "/readyz"} else self.reply(404, {"error": "not_found"})
    def do_POST(self):
        if self.path != "/v1/intake":
            return self.reply(404, {"error": "not_found"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > MAX_BODY:
                return self.reply(413, {"error": "invalid_body_size"})
            authorization = self.headers.get("Authorization", "")
            if not authorization.startswith("Bearer "):
                raise PermissionError("bearer token required")
            receipt = json.loads(self.rfile.read(size))
            if self.headers.get("Idempotency-Key") != receipt.get("receiptId"):
                raise ValueError("idempotency key mismatch")
            INTAKE.review(authorization.removeprefix("Bearer "))
            disposition, ack = INTAKE.accept(receipt)
            self.reply(201 if disposition == "accepted" else 200, ack)
        except PermissionError as error:
            self.reply(403, {"error": str(error)})
        except RuntimeError as error:
            self.reply(409, {"error": str(error)})
        except (ValueError, KeyError, json.JSONDecodeError):
            self.reply(400, {"error": "invalid_receipt"})
        except (OSError, urllib.error.URLError):
            self.reply(503, {"error": "identity_verifier_unavailable"})
    def log_message(self, *_args):
        pass

if __name__ == "__main__":
    http.server.ThreadingHTTPServer(("0.0.0.0", 19445), Handler).serve_forever()
