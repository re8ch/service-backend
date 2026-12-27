"""Validate scoped OpenAPI supplier input emitted by Identity's revision.py.

Print material for the reviewed supplier installation, never a claim of a
Ready binding. Use a private disposable PostgreSQL instance solely to hash
JSONB. No live database connection or credential is consumed.
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from register import ACTIONS, SLOTS, draft, plan


def check(slot, doc):
    provider = doc["provider"]
    origin = f"https://merchant-{slot}.service.re8ch.com"
    api = provider["openapi"]
    if (provider["toolRef"] != plan(slot)["toolRef"] or
            provider["providerAudience"] != origin or api["servers"] != [{"url": origin}] or
            provider["allowedScopes"] != sorted(plan(slot)["scopes"]) or
            set(api["paths"]) != {"/v1/" + name for name in ACTIONS}):
        raise ValueError("reviewed service, operation or scope mismatch")
    expected = {}
    for action in ACTIONS:
        method = "get" if action == "observe" else "post"
        path = api["paths"]["/v1/" + action]
        name = f"merchant_{slot}_{action}"
        if (set(path) != {method} or path[method]["operationId"] != name or
                path[method]["x-re8ch-scopes"] != [f"merchant.{slot}.{action}"]):
            raise ValueError("incorrect operation binding")
        schema = {"type": "object", "additionalProperties": False}
        if method == "post":
            schema["properties"] = {}
            if path[method]["requestBody"]["content"]["application/json"]["schema"] != schema:
                raise ValueError("unexpected action parameters")
        expected["oas_" + name] = schema
    if len(doc["tools"]) != 3 or {t["name"]: t["inputSchema"] for t in doc["tools"]} != expected:
        raise ValueError("unexpected published schema")


def digest(value):
    pg = Path(subprocess.check_output(["pg_config", "--bindir"], text=True).strip())
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        data = Path(folder) / "data"
        env = {"PATH": os.environ["PATH"], "PGHOST": folder,
               "PGDATABASE": "postgres", "PGUSER": "postgres", "LC_ALL": "C"}

        def run(binary, *args):
            return subprocess.check_output([pg / binary, *args], env=env, text=True)

        run("initdb", "-D", data, "--no-locale", "-E", "UTF8", "-U", "postgres",
            "--auth-local=trust", "--auth-host=reject")
        run("pg_ctl", "-D", data, "-l", Path(folder) / "server.log", "-o",
            f"-k {folder} -c listen_addresses='' -c default_transaction_read_only=on", "-w", "start")
        try:
            # PostgreSQL's JSONB text is the canonical form for Catalog revision hashes.
            payload = json.dumps(value, allow_nan=False).encode().hex()
            query = ("SELECT encode(sha256(convert_to(convert_from(decode('" + payload +
                     "','hex'),'UTF8')::jsonb::text,'UTF8')),'hex')")
            return run("psql", "-XAt", "-v", "ON_ERROR_STOP=1", "-c", query).strip()
        finally:
            run("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("slot", choices=SLOTS)
    slot = parser.parse_args().slot
    doc = json.load(sys.stdin)
    check(slot, doc)
    json.dump({"serviceInstanceRef": draft(slot)["endpointRef"], "owner": "re8ch",
               "definitionSha256": digest(doc["provider"]), **doc}, sys.stdout, indent=2)
    print()
