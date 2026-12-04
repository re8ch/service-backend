#!/usr/bin/env python3
"""Check the draft 8i/host boundary. This program has no cluster or write client."""
import argparse
import hashlib
import json
from pathlib import Path

import jsonschema

ROOT = Path(__file__).resolve().parents[2]
MODULE_ROOT = ROOT / "modules/8i"


def validate(binding, module_path=None, schema_path=None, require_deployable=False):
    module_path = Path(module_path or MODULE_ROOT / "module.json")
    schema_path = Path(schema_path or MODULE_ROOT / "host-binding.schema.json")
    module = json.loads(module_path.read_text())
    schema = json.loads(schema_path.read_text())
    jsonschema.Draft202012Validator.check_schema(schema)
    jsonschema.validate(binding, schema)
    spec = binding["spec"]
    if spec["module"]["contractDigest"] != "sha256:" + hashlib.sha256(module_path.read_bytes()).hexdigest():
        raise ValueError("binding does not lock this exact producer contract")
    if spec["module"]["repository"] != module["spec"]["producer"]:
        raise ValueError("producer identity mismatch")
    required = set(module["spec"]["coreCapabilities"])
    for feature in spec["features"]:
        required.update(module["spec"]["features"][feature])
    missing = required - set(spec["capabilities"])
    if missing:
        raise ValueError("host capabilities missing: " + ", ".join(sorted(missing)))
    namespaces = set(spec["namespaces"].values())
    ownership = module["spec"]["ownership"]
    for obj in spec.get("writeSet", []):
        if obj["kind"] in ownership["forbiddenRuntimeKinds"]:
            raise ValueError("host/bootstrap/data ownership cannot enter the product write set")
        if obj["name"] in ownership["reservedHostObjects"]:
            raise ValueError("shared host control-plane object cannot enter the product write set")
        if obj["namespace"] not in namespaces:
            raise ValueError("object is outside the installation namespace binding")
        if obj.get("controllerGenerated"):
            raise ValueError("controller-generated children must not be replayed by GitOps")
    if require_deployable:
        raise ValueError("contract-only: renderer and real cross-cluster qualification are not implemented")
    return {"valid": True, "activationPermitted": False,
            "acceptedStateKey": [module["metadata"]["name"],
                                 spec["target"]["clusterIdentityDigest"], spec["installationId"]],
            "qualification": module["spec"]["maturity"]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binding", type=Path)
    parser.add_argument("--module", type=Path)
    parser.add_argument("--schema", type=Path)
    parser.add_argument("--require-deployable", action="store_true")
    args = parser.parse_args()
    result = validate(json.loads(args.binding.read_text()), args.module, args.schema, args.require_deployable)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
