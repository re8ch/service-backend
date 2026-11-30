#!/usr/bin/env python3
"""Validate the steady-state delivery authority."""

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
AUTHORITY = ROOT / "operations/delivery/authority.yaml"
YAML_SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def main() -> None:
    authority = yaml.load(AUTHORITY.read_text(), Loader=YAML_SAFE_LOADER)
    spec = authority["spec"]
    assert authority["kind"] == "DeliveryAuthority"
    assert spec["writer"] == "bounded-cloud-ssa"
    assert spec["runtimeAuthority"] == "kubernetes"
    assert spec["objectOwnership"] == "single-active-writer"
    assert set(spec["domains"]) == {
        "agent-runtime",
        "identity-access",
        "networking",
        "observability-metering",
    }
    repositories = set()
    environments = set()
    for name, domain in spec["domains"].items():
        assert set(domain) == {"repository", "ref", "workflow", "environment"}, name
        assert domain["repository"].startswith("https://github.com/")
        assert domain["ref"] == "refs/heads/main"
        assert domain["workflow"] == ".github/workflows/static-release.yml"
        assert domain["repository"] not in repositories
        assert domain["environment"] not in environments
        repositories.add(domain["repository"])
        environments.add(domain["environment"])
    print("validated steady-state delivery authority")


if __name__ == "__main__":
    main()
