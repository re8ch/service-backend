#!/usr/bin/env python3
"""Compare reviewed COPY inputs with a signed image; never execute that image."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import selectors
import shlex
import subprocess
import tarfile
import time
import uuid

REPOSITORY = "registry.re8ch.com/image/re8ch-ai-operations"
SIGNER = "https://github.com/re8ch/service-backend/.github/workflows/tenant-release.yml@refs/heads/main"
ISSUER = "https://token.actions.githubusercontent.com"
DOCKERFILE = "clusters/re8ch/components/ai-operations/Dockerfile"
PREFIX = "clusters/re8ch/components/ai-operations/"
# Deliberately reviewed, not discovered dynamically from untrusted image paths.
MAPPINGS = (
    ("operations/cloud-platform/requirements-observability.txt", "/tmp/requirements-observability.txt"),
    ("operations/cloud-platform/re8ch_observability.py", "/app/re8ch_observability.py"),
    *((PREFIX + name, "/app/" + name) for name in (
        "ai_operations_mcp.py", "grafana_exploration.py", "grafana_capabilities.json",
        "harbor_integration.py", "harbor_supply_chain.py", "tenant_infrastructure.py",
        "tenant_control_controller.py", "invocation_token_issuer.py", "eighti_invocation.py",
        "tenant_provider_reconciler.py",
        "alignment_mcp.py", "agent_federation_controller.py", "agent_product_worker.py", "agent_product_scope.json",
        "agent_town_supervisor.py", "tenant_claims.py")),
    ("operations/tenant-broker/contracts.py", "/app/tenant_claim_contracts.py"),
    ("operations/registry-promotion-broker/registry_promotion_runtime.py", "/app/registry-promotion-broker/registry_promotion_runtime.py"),
    ("operations/registry-promotion-broker/server.py", "/app/registry-promotion-broker/server.py"),
    ("operations/registry-promotion-broker/provider.py", "/app/registry-promotion-broker/provider.py"),
    ("operations/releases/registry_promotion_client.py", "/app/registry_promotion_client.py"),
    ("operations/cloud-platform/native_gitops_auth.py", "/app/native_gitops_auth.py"),
)
MAX_FILE = 2 * 1024 * 1024
MAX_ARCHIVE = MAX_FILE + 128 * 1024


class InspectionError(Exception):
    pass


def command(args, *, timeout=120):
    try:
        result = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise InspectionError("inspection dependency unavailable") from None
    if result.returncode:
        raise InspectionError("inspection dependency rejected request")
    return result.stdout


def validate_image(image):
    if not re.fullmatch(re.escape(REPOSITORY) + r"@sha256:[a-f0-9]{64}", image):
        raise InspectionError("fixed repository and immutable digest required")


def validate_copy_map(dockerfile):
    copies = []
    for line in dockerfile.splitlines():
        instruction = line.split(maxsplit=1)
        if instruction and instruction[0].upper() == "COPY":
            words = shlex.split(line, comments=True)
            if len(words) != 3:
                raise InspectionError("Dockerfile COPY mapping requires review")
            copies.append(tuple(words[1:]))
    if tuple(copies) != MAPPINGS:
        raise InspectionError("Dockerfile COPY mapping requires review")


def source_bytes(revision):
    if not re.fullmatch(r"[a-f0-9]{40}", revision):
        raise InspectionError("full source revision required")
    command(["git", "merge-base", "--is-ancestor", revision, "refs/remotes/origin/main"])
    validate_copy_map(command(["git", "show", revision + ":" + DOCKERFILE]).decode())
    expected = {}
    for source, destination in MAPPINGS:
        entry = command(["git", "ls-tree", revision, "--", source]).decode().split()
        if len(entry) != 4 or entry[0] not in {"100644", "100755"} or entry[1] != "blob":
            raise InspectionError("source file must be a regular Git blob")
        size = int(command(["git", "cat-file", "-s", revision + ":" + source]))
        if size > MAX_FILE:
            raise InspectionError("source file exceeds inspection bound")
        content = command(["git", "show", revision + ":" + source])
        if len(content) > MAX_FILE:
            raise InspectionError("source file exceeds inspection bound")
        expected[destination] = content
    return expected


def archive_file(raw, image_path):
    if len(raw) > MAX_ARCHIVE:
        raise InspectionError("image file archive exceeds bound")
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
            members = archive.getmembers()
            if len(members) != 1:
                raise InspectionError("image file must be one regular archive member")
            member = members[0]
            if (not member.isreg() or member.issparse() or member.size > MAX_FILE
                    or member.name != Path(image_path).name):
                raise InspectionError("image file must be a bounded regular file")
            content = archive.extractfile(member).read(MAX_FILE + 1)
            if len(content) != member.size:
                raise InspectionError("image file is truncated")
            return content
    except (tarfile.TarError, EOFError, OSError):
        raise InspectionError("invalid image file archive") from None


def image_file(container, path):
    # Stream a single fixed path, never export or extract the whole filesystem.
    with subprocess.Popen(["docker", "cp", container + ":" + path, "-"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            chunks, size, deadline = [], 0, time.monotonic() + 45
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise InspectionError("image file read timed out")
                    chunk = process.stdout.read1(min(65536, MAX_ARCHIVE + 1 - size))
                    if not chunk:
                        break
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > MAX_ARCHIVE:
                        raise InspectionError("image file archive exceeds bound")
            try:
                process.wait(timeout=max(0.01, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                raise InspectionError("image file read timed out") from None
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        if process.returncode:
            raise InspectionError("image file missing or unreadable")
    return archive_file(b"".join(chunks), path)


def compare_files(expected, read_image):
    rows = []
    for source, path in MAPPINGS:
        actual = read_image(path)
        expected_hash = hashlib.sha256(expected[path]).hexdigest()
        actual_hash = hashlib.sha256(actual).hexdigest()
        if actual_hash != expected_hash:
            raise InspectionError("image source file hash mismatch")
        rows.append({"sourcePath": source, "imagePath": path,
                     "expectedSha256": expected_hash, "actualSha256": actual_hash})
    return rows


def inspect(image, revision):
    validate_image(image)
    expected = source_bytes(revision)  # Reject input before any registry access.
    command(["cosign", "verify", "--certificate-identity", SIGNER,
             "--certificate-oidc-issuer", ISSUER, image])
    command(["docker", "pull", "--platform", "linux/amd64", image], timeout=300)
    config = json.loads(command(["docker", "image", "inspect", image]))
    if (len(config) != 1 or config[0].get("Os") != "linux" or config[0].get("Architecture") != "amd64"
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", config[0].get("Id", ""))
            or image not in config[0].get("RepoDigests", [])):
        raise InspectionError("image content identity mismatch")
    # Keep a generated name before create, so even a lost create response can
    # be cleaned without listing or touching unrelated containers.
    name = "re8ch-source-inspect-" + uuid.uuid4().hex
    try:
        container = command(["docker", "create", "--name", name, "--network", "none", "--entrypoint", "/bin/false", image]).decode().strip()
        if not re.fullmatch(r"[a-f0-9]{64}", container):
            raise InspectionError("invalid temporary container identity")
        files = compare_files(expected, lambda path: image_file(container, path))
    finally:
        command(["docker", "rm", "--force", "--volumes", name])
    return {"version": 1, "image": image, "configDigest": config[0]["Id"],
            "sourceRepository": "re8ch/service-backend", "sourceRevision": revision,
            "inspectionRevision": os.environ.get("GITHUB_SHA", ""),
            "inspectionRunId": os.environ.get("GITHUB_RUN_ID", ""),
            "signature": {"verified": True, "identity": SIGNER, "issuer": ISSUER},
            "scope": "only the sixteen reviewed COPY source-file bytes; excludes base/apk/pip and SLSA provenance",
            "files": files, "matched": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--digest", required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    image = REPOSITORY + "@" + args.digest
    try:
        receipt = inspect(image, args.source_revision)
    except (InspectionError, ValueError, UnicodeError, KeyError, TypeError):
        raise SystemExit("Tenant image source inspection failed; no matching receipt issued") from None
    args.output.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n")


if __name__ == "__main__":
    main()
