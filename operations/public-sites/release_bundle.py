#!/usr/bin/env python3
"""Create and verify immutable static-site release bundles."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import tarfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath


SCHEMA_VERSION = "delivery.re8ch.com/static-site-release/v1"
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")


def canonical(value: object) -> bytes:
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode()


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def _safe_files(root: Path) -> list[Path]:
    if not root.is_dir():
        raise ValueError(f"static output is not a directory: {root}")
    if not (root / "index.html").is_file():
        raise ValueError("static output must contain index.html")
    files = []
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        if path.is_symlink():
            raise ValueError(f"static output contains a symlink: {path.relative_to(root)}")
        if path.is_file():
            files.append(path)
        elif not path.is_dir():
            raise ValueError(f"static output contains a special file: {path.relative_to(root)}")
    if not files:
        raise ValueError("static output is empty")
    return files


def create_archive(root: Path, destination: Path) -> None:
    files = _safe_files(root)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("wb") as raw:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.PAX_FORMAT) as archive:
                for path in files:
                    relative = path.relative_to(root).as_posix()
                    info = archive.gettarinfo(str(path), arcname=relative)
                    info.uid = 0
                    info.gid = 0
                    info.uname = ""
                    info.gname = ""
                    info.mtime = 0
                    info.mode = 0o755 if path.stat().st_mode & 0o111 else 0o644
                    with path.open("rb") as stream:
                        archive.addfile(info, stream)


def _validate_id(name: str, value: object) -> str:
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise ValueError(f"{name} must be a lowercase identifier")
    return value


def validate_manifest(value: object) -> dict:
    if not isinstance(value, dict):
        raise ValueError("release manifest must be an object")
    expected = {
        "schemaVersion", "siteId", "deploymentId", "sourceSha", "brandCatalogGitSha",
        "brandCatalogSha256", "buildConfig", "createdAt", "artifact",
    }
    if set(value) != expected:
        raise ValueError(f"release manifest fields differ: {sorted(set(value) ^ expected)}")
    if value["schemaVersion"] != SCHEMA_VERSION:
        raise ValueError("unsupported release manifest schemaVersion")
    _validate_id("siteId", value["siteId"])
    _validate_id("deploymentId", value["deploymentId"])
    if not isinstance(value["sourceSha"], str) or not SHA_RE.fullmatch(value["sourceSha"]):
        raise ValueError("sourceSha must be a lowercase 40-character Git SHA")
    if not isinstance(value["brandCatalogGitSha"], str) or not SHA_RE.fullmatch(value["brandCatalogGitSha"]):
        raise ValueError("brandCatalogGitSha must be a lowercase 40-character Git SHA")
    if not isinstance(value["brandCatalogSha256"], str) or not DIGEST_RE.fullmatch(value["brandCatalogSha256"]):
        raise ValueError("brandCatalogSha256 must be a lowercase SHA-256")
    if not isinstance(value["buildConfig"], str) or not value["buildConfig"].strip():
        raise ValueError("buildConfig must be non-empty")
    try:
        created_at = datetime.fromisoformat(value["createdAt"].replace("Z", "+00:00"))
    except (AttributeError, ValueError) as error:
        raise ValueError("createdAt must be an ISO-8601 timestamp") from error
    if created_at.utcoffset() is None:
        raise ValueError("createdAt must include a timezone")
    artifact = value["artifact"]
    if not isinstance(artifact, dict) or set(artifact) != {"file", "sha256", "sizeBytes"}:
        raise ValueError("artifact must contain only file, sha256 and sizeBytes")
    if not isinstance(artifact["file"], str) or PurePosixPath(artifact["file"]).name != artifact["file"]:
        raise ValueError("artifact.file must be a basename")
    if not isinstance(artifact["sha256"], str) or not DIGEST_RE.fullmatch(artifact["sha256"]):
        raise ValueError("artifact.sha256 must be a lowercase SHA-256")
    if not isinstance(artifact["sizeBytes"], int) or artifact["sizeBytes"] <= 0:
        raise ValueError("artifact.sizeBytes must be positive")
    return value


def create_release(args: argparse.Namespace) -> dict:
    site_id = _validate_id("siteId", args.site_id)
    deployment_id = _validate_id("deploymentId", args.deployment_id)
    if not SHA_RE.fullmatch(args.source_sha):
        raise ValueError("sourceSha must be a lowercase 40-character Git SHA")
    if not SHA_RE.fullmatch(args.brand_catalog_git_sha):
        raise ValueError("brandCatalogGitSha must be a lowercase 40-character Git SHA")
    if not DIGEST_RE.fullmatch(args.brand_catalog_sha256):
        raise ValueError("brandCatalogSha256 must be a lowercase SHA-256")
    output_directory = args.output_directory.resolve()
    release_dir = args.release_dir.resolve()
    if release_dir.is_relative_to(output_directory):
        raise ValueError("release directory must be outside the static output")
    release_dir.mkdir(parents=True, exist_ok=True)
    bundle_name = f"{site_id}-{deployment_id}-{args.source_sha[:12]}.tar.gz"
    bundle_path = release_dir / bundle_name
    create_archive(output_directory, bundle_path)
    created_at = args.created_at or datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    manifest = validate_manifest({
        "schemaVersion": SCHEMA_VERSION,
        "siteId": site_id,
        "deploymentId": deployment_id,
        "sourceSha": args.source_sha,
        "brandCatalogGitSha": args.brand_catalog_git_sha,
        "brandCatalogSha256": args.brand_catalog_sha256,
        "buildConfig": args.build_config,
        "createdAt": created_at,
        "artifact": {
            "file": bundle_name,
            "sha256": digest(bundle_path),
            "sizeBytes": bundle_path.stat().st_size,
        },
    })
    manifest_path = release_dir / "release-manifest.json"
    manifest_path.write_bytes(canonical(manifest))
    return {"bundle": str(bundle_path), "manifest": str(manifest_path), "artifact_sha256": manifest["artifact"]["sha256"]}


def _validate_archive(bundle: Path) -> None:
    seen = set()
    has_index = False
    with tarfile.open(bundle, "r:gz") as archive:
        for member in archive.getmembers():
            path = PurePosixPath(member.name)
            if path.is_absolute() or ".." in path.parts or member.name in seen:
                raise ValueError(f"unsafe archive member: {member.name}")
            if not member.isfile():
                raise ValueError(f"archive contains a non-file member: {member.name}")
            seen.add(member.name)
            has_index |= member.name == "index.html"
    if not has_index:
        raise ValueError("release archive does not contain index.html")


def verify_release(release_dir: Path, expected_sha256: str | None = None) -> dict:
    manifest_path = release_dir / "release-manifest.json"
    manifest = validate_manifest(json.loads(manifest_path.read_text(encoding="utf-8")))
    bundle_path = release_dir / manifest["artifact"]["file"]
    actual = digest(bundle_path)
    if actual != manifest["artifact"]["sha256"]:
        raise ValueError("release bundle digest does not match its manifest")
    if bundle_path.stat().st_size != manifest["artifact"]["sizeBytes"]:
        raise ValueError("release bundle size does not match its manifest")
    if expected_sha256 and actual != expected_sha256:
        raise ValueError("release bundle digest does not match the selected digest")
    _validate_archive(bundle_path)
    return {
        "bundle": str(bundle_path),
        "manifest": str(manifest_path),
        "artifact_sha256": actual,
        "site_id": manifest["siteId"],
        "deployment_id": manifest["deploymentId"],
        "source_sha": manifest["sourceSha"],
        "brand_catalog_git_sha": manifest["brandCatalogGitSha"],
        "brand_catalog_sha256": manifest["brandCatalogSha256"],
    }


def write_outputs(result: dict, github_output: Path | None) -> None:
    print(json.dumps(result, sort_keys=True))
    if github_output:
        with github_output.open("a", encoding="utf-8") as stream:
            for name, value in result.items():
                stream.write(f"{name}={value}\n")


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser()
    subparsers = value.add_subparsers(dest="operation", required=True)
    create = subparsers.add_parser("create")
    create.add_argument("--output-directory", type=Path, required=True)
    create.add_argument("--release-dir", type=Path, required=True)
    create.add_argument("--site-id", required=True)
    create.add_argument("--deployment-id", required=True)
    create.add_argument("--source-sha", required=True)
    create.add_argument("--brand-catalog-git-sha", required=True)
    create.add_argument("--brand-catalog-sha256", required=True)
    create.add_argument("--build-config", required=True)
    create.add_argument("--created-at")
    create.add_argument("--github-output", type=Path)
    verify = subparsers.add_parser("verify")
    verify.add_argument("--release-dir", type=Path, required=True)
    verify.add_argument("--expected-sha256")
    verify.add_argument("--github-output", type=Path)
    return value


def main() -> None:
    args = parser().parse_args()
    if args.operation == "create":
        result = create_release(args)
    else:
        if args.expected_sha256 and not DIGEST_RE.fullmatch(args.expected_sha256):
            raise ValueError("expected SHA-256 must be 64 lowercase hex characters")
        result = verify_release(args.release_dir.resolve(), args.expected_sha256)
    write_outputs(result, args.github_output)


if __name__ == "__main__":
    main()
