"""Read one of two reviewed platform image locks; never accept an arbitrary target."""
from __future__ import annotations

import argparse
from pathlib import Path
import re

import yaml

SOURCE_REPOSITORY = "https://github.com/re8ch/harbor-supply-chain-worker"
SOURCE_IMAGE = "ghcr.io/re8ch/harbor-supply-chain-worker"
ISSUER = "https://token.actions.githubusercontent.com"
COMPONENTS = {
    "worker": ("harbor-supply-chain-worker", "release.yaml@refs/tags/v[0-9]+\\.[0-9]+\\.[0-9]+", "re8ch-harbor-supply-chain"),
    "source-broker": ("runtime-source-broker", "source-broker-release.yaml@refs/heads/main", "re8ch-runtime-source-broker"),
}


def reviewed_component(root: Path, component: str) -> dict[str, str]:
    if component not in COMPONENTS:
        raise ValueError("unreviewed supply-chain component")
    name, signer_suffix, target = COMPONENTS[component]
    document = yaml.safe_load((root / "operations/releases" / f"{name}-image.yaml").read_text())
    if (document.get("apiVersion") != "delivery.re8ch.com/image-source/v1alpha1"
            or document.get("kind") != "ImageSource" or document.get("metadata", {}).get("name") != name):
        raise ValueError("image lock identity mismatch")
    spec = document["spec"]
    if not re.fullmatch(re.escape(SOURCE_IMAGE) + r"@sha256:[0-9a-f]{64}", spec["source"]):
        raise ValueError("source must be the reviewed immutable platform image")
    if spec.get("sourceRepository") != SOURCE_REPOSITORY or not re.fullmatch(r"[0-9a-f]{40}", spec["sourceRevision"]):
        raise ValueError("unreviewed source repository or revision")
    if not re.fullmatch(re.escape(SOURCE_REPOSITORY + "/.github/workflows/") + signer_suffix, spec["signer"]):
        raise ValueError("source signer does not match its component")
    if spec["issuer"] != ISSUER:
        raise ValueError("unreviewed signature issuer")
    if not re.fullmatch(re.escape(SOURCE_REPOSITORY) + r"/actions/runs/[1-9][0-9]*", spec.get("releaseRun", "")):
        raise ValueError("source release evidence is missing")
    return {"source": spec["source"], "revision": spec["sourceRevision"], "signer": spec["signer"],
            "issuer": ISSUER, "target": "registry.re8ch.com/image/" + target, "component": component}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--component", choices=tuple(COMPONENTS), default="worker")
    args = parser.parse_args()
    for key, value in reviewed_component(Path(__file__).resolve().parents[2], args.component).items():
        print(f"{key}={value}")
