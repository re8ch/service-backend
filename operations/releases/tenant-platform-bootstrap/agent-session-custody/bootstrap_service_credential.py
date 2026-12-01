#!/usr/bin/env python3
"""One reviewed bounded bootstrap; generated values never leave child stdin."""
import json
import secrets
import subprocess
import sys

TARGETS = (("credential-broker", "agent-session-custody-service"), ("auth", "agent-session-custody-client"))

def command(args, **kwargs):
    return subprocess.run(["k3s", "kubectl", *args], capture_output=True, check=False, **kwargs)

def main():
    apply = sys.argv[1:] == ["--apply"]
    if sys.argv[1:] not in ([], ["--apply"]):
        raise SystemExit("only --apply is supported")
    for namespace, name in TARGETS:
        result = command(["get", "secret", name, "-n", namespace, "-o", "name", "--ignore-not-found"])
        if result.returncode or result.stdout.strip():
            raise SystemExit("bootstrap requires both exact credential objects absent; no overwrite or rotation")
    if not apply:
        print(json.dumps({"state": "planned", "targets": TARGETS, "credentialMaterialReturned": False}))
        return
    token = secrets.token_urlsafe(48)
    created = []
    for namespace, name in TARGETS:
        obj = {"apiVersion": "v1", "kind": "Secret", "metadata": {"namespace": namespace, "name": name,
               "labels": {"app.kubernetes.io/managed-by": "agent-session-custody-bootstrap"}},
               "type": "Opaque", "stringData": {"token": token}}
        result = command(["create", "-f", "-"], input=json.dumps(obj).encode())
        if result.returncode:
            for old_ns, old_name in created:
                command(["delete", "secret", old_name, "-n", old_ns])
            raise SystemExit("exact credential bootstrap failed; no credential output")
        created.append((namespace, name))
    print(json.dumps({"state": "created", "targets": TARGETS, "credentialMaterialReturned": False}))
if __name__ == "__main__":
    main()
