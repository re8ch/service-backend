#!/usr/bin/env python3
"""Verify the locked 8i producer contract and the host side of its disabled binding."""
import argparse
import hashlib
import importlib.util
import json
import re
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTRACT_ROOT = ROOT / "contracts/product-modules/8i"
FILES = {"module.json": "modules/8i/module.json",
         "host-binding.schema.json": "modules/8i/host-binding.schema.json",
         "validate_8i.py": "operations/modules/validate_8i.py"}


def load_producer(root=CONTRACT_ROOT):
    root = Path(root)
    lock = json.loads((root / "producer-lock.json").read_text())
    if (lock.get("repository") != "8iops/agent-gitops"
            or not re.fullmatch("[0-9a-f]{40}", lock.get("revision", ""))
            or lock["revision"] == "0" * 40
            or lock.get("phase") != "contract-only"
            or set(lock.get("files", {})) != set(FILES)):
        raise ValueError("producer lock identity, phase or immutable revision is invalid")
    for name, source in FILES.items():
        pinned = lock["files"][name]
        if (pinned["upstreamPath"] != source or
                hashlib.sha256((root / name).read_bytes()).hexdigest() != pinned["sha256"]):
            raise ValueError("vendored producer contract differs from its immutable lock")
    spec = importlib.util.spec_from_file_location("locked_8i_contract", root / "validate_8i.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return lock, module


def validate(binding=None, root=CONTRACT_ROOT, verify_upstream=False):
    root = Path(root)
    lock, producer = load_producer(root)
    if verify_upstream:
        for name, source in FILES.items():
            url = f"https://raw.githubusercontent.com/8iops/agent-gitops/{lock['revision']}/{source}"
            with urllib.request.urlopen(url, timeout=30) as response:
                content = response.read()
            if hashlib.sha256(content).hexdigest() != lock["files"][name]["sha256"]:
                raise ValueError("upstream producer revision does not match the consumer lock")
    value = binding or json.loads((root / "reference-binding.json").read_text())
    if value["spec"]["module"]["sourceRevision"] != lock["revision"]:
        raise ValueError("binding uses a different producer revision")
    result = producer.validate(value, root / "module.json", root / "host-binding.schema.json")
    return {**result, "producerRevision": lock["revision"], "upstreamVerified": verify_upstream}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--binding", type=Path)
    parser.add_argument("--verify-upstream", action="store_true")
    args = parser.parse_args()
    binding = json.loads(args.binding.read_text()) if args.binding else None
    print(json.dumps(validate(binding, verify_upstream=args.verify_upstream)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
