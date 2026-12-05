#!/usr/bin/env python3
"""Policy for the existing tenant image promotion; never build or deploy an image."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess

REPOSITORY = "re8ch/service-backend"
REPOSITORY_ID = "1367237854"
OWNER_ID = "283958313"
SOURCE_REPOSITORY = "ghcr.io/re8ch/service-backend-tenant-mcp"
TARGET_REPOSITORY = "registry.re8ch.com/image/re8ch-tenant-mcp"
WORKFLOW = ".github/workflows/tenant-go-release.yml"
SOURCE_REF = "refs/heads/main"
REPOSITORY_URI = "https://github.com/" + REPOSITORY
SIGNER = REPOSITORY_URI + "/" + WORKFLOW + "@" + SOURCE_REF
ISSUER = "https://token.actions.githubusercontent.com"
DIGEST = re.compile(r"sha256:[a-f0-9]{64}")
REVISION = re.compile(r"[a-f0-9]{40}")
INVOCATION = re.compile(re.escape(REPOSITORY_URI) + r"/actions/runs/([1-9][0-9]*)/attempts/([1-9][0-9]*)")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def verified_certificate(entry, digest):
    # Only gh's successful verificationResult is policy input. Never decode an
    # unverified bundle or derive source identity from caller-controlled predicate.
    result = entry["verificationResult"]
    require(result["mediaType"] == "application/vnd.dev.sigstore.verificationresult+json;version=0.1", "unsupported verification result")
    require(bool(result["verifiedTimestamps"]), "missing verified timestamp")
    cert = result["signature"]["certificate"]
    fixed = {
        "issuer": ISSUER, "subjectAlternativeName": SIGNER, "buildSignerURI": SIGNER,
        "buildConfigURI": SIGNER, "githubWorkflowRepository": REPOSITORY,
        "githubWorkflowRef": SOURCE_REF, "sourceRepositoryURI": REPOSITORY_URI,
        "sourceRepositoryRef": SOURCE_REF, "sourceRepositoryIdentifier": REPOSITORY_ID,
        "sourceRepositoryOwnerIdentifier": OWNER_ID, "sourceRepositoryOwnerURI": "https://github.com/re8ch", "runnerEnvironment": "github-hosted",
    }
    require(all(cert.get(k) == value for k, value in fixed.items()), "unreviewed attestation signer or source")
    revision = cert.get("sourceRepositoryDigest", "")
    require(bool(REVISION.fullmatch(revision)), "invalid certified source revision")
    require(all(cert.get(k) == revision for k in ("buildSignerDigest", "buildConfigDigest", "githubWorkflowSHA")), "certificate source/workflow digest mismatch")
    invocation = INVOCATION.fullmatch(cert.get("runInvocationURI", ""))
    require(invocation is not None, "unreviewed run invocation")
    statement = result["statement"]
    require(statement.get("_type") == "https://in-toto.io/Statement/v1" and statement.get("predicateType") == "https://slsa.dev/provenance/v1", "unreviewed statement type")
    require(statement.get("subject") == [{"name": SOURCE_REPOSITORY, "digest": {"sha256": digest.removeprefix("sha256:")}}], "attested subject mismatch")
    return cert, revision, int(invocation[1]), int(invocation[2])


def fresh_release(cert, revision, run_id, attempt, fetch):
    run = fetch(f"repos/{REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}", False)
    require(run.get("id") == run_id and run.get("run_attempt") == attempt, "run invocation identity mismatch")
    require(run.get("head_sha") == revision and run.get("head_branch") == "main", "run source revision mismatch")
    require(run.get("path") == WORKFLOW and run.get("name") == "tenant-go-release", "unexpected build workflow")
    require(run.get("repository", {}).get("full_name") == REPOSITORY and str(run["repository"].get("id")) == REPOSITORY_ID, "unexpected build repository")
    event = run.get("event")
    require(event in {"push", "workflow_dispatch"} and cert.get("buildTrigger") == cert.get("githubWorkflowTrigger") == event, "unreviewed build trigger")
    # Promotion can be dispatched by finalize before its trailing steps finish.
    # The actual release job and attestation step must already have succeeded.
    pages = fetch(f"repos/{REPOSITORY}/actions/runs/{run_id}/attempts/{attempt}/jobs?per_page=100", True)
    require(isinstance(pages, list) and pages, "incomplete build job observation")
    jobs = [job for page in pages for job in page["jobs"]]
    require(all(type(page.get("total_count")) is int and page["total_count"] == len(jobs) for page in pages), "incomplete build job pagination")
    require(len({j["id"] for j in jobs}) == len(jobs), "duplicate build job observation")
    for name in ("release", "finalize"):
        matches = [job for job in jobs if job.get("name") == name]
        require(len(matches) == 1, "missing unique build/attestation job")
        job = matches[0]
        require(job.get("run_id") == run_id and job.get("run_attempt") == attempt and job.get("head_sha") == revision, "job source identity mismatch")
        if name == "release":
            require(job.get("status") == "completed" and job.get("conclusion") == "success", "source is reuse/skipped or unsuccessful build")
            step = "Run ./operations/mcp-conformance/release-tenant-infrastructure.sh"
        else:
            step = "Attest immutable GHCR image"
        steps = [s for s in job.get("steps", []) if s.get("name") == step]
        require(len(steps) == 1 and steps[0].get("status") == "completed" and steps[0].get("conclusion") == "success", "actual build/attestation step did not succeed")


def verified_source(verification, digest, fetch):
    require(bool(DIGEST.fullmatch(digest)), "invalid source digest")
    require(isinstance(verification, list) and verification, "missing successful gh verification results")
    accepted = []
    for entry in verification:
        try:
            cert, revision, run_id, attempt = verified_certificate(entry, digest)
            fresh_release(cert, revision, run_id, attempt, fetch)
            accepted.append({"sourceRevision": revision, "sourceRun": f"{REPOSITORY_URI}/actions/runs/{run_id}",
                             "sourceInvocation": cert["runInvocationURI"], "signerWorkflow": SIGNER})
        except (ValueError, KeyError, TypeError):
            continue
    require(bool(accepted), "no verified fresh build source; reuse/skipped build needs original proof")
    require(len({a["sourceRevision"] for a in accepted}) == 1, "ambiguous verified build sources")
    return {"apiVersion": "delivery.re8ch.com/verified-image-source/v1alpha1", "source": SOURCE_REPOSITORY + "@" + digest,
            "sourceDigest": digest, "verificationOutputSHA256": hashlib.sha256(json.dumps(verification, sort_keys=True, separators=(",", ":")).encode()).hexdigest(), **accepted[0]}


def selected_child(index, digest):
    require(bool(DIGEST.fullmatch(digest)), "invalid source digest")
    if "manifests" not in index:
        content_identity(index)
        return digest
    matches = [m for m in index["manifests"] if m.get("platform", {}).get("os") == "linux" and m.get("platform", {}).get("architecture") == "amd64"]
    require(len(matches) == 1, "expected exactly one linux/amd64 child manifest")
    selected = matches[0]["digest"]
    require(bool(DIGEST.fullmatch(selected)), "invalid child manifest digest")
    return selected


def content_identity(manifest):
    require("manifests" not in manifest, "copy must contain only the selected image manifest")
    require(manifest.get("schemaVersion") == 2, "unsupported image manifest")
    config = manifest["config"]["digest"]
    layers = [layer["digest"] for layer in manifest["layers"]]
    require(bool(DIGEST.fullmatch(config)) and bool(layers) and all(DIGEST.fullmatch(x) for x in layers), "missing config/layer digest proof")
    return {"config": config, "layers": layers}


def promotion_receipt(evidence, index, source_manifest, target_manifest, local_image, target_digest, promotion_revision, promotion_run):
    require(evidence.get("apiVersion") == "delivery.re8ch.com/verified-image-source/v1alpha1", "verified source evidence required")
    digest = evidence["sourceDigest"]
    require(evidence.get("source") == SOURCE_REPOSITORY + "@" + digest and bool(REVISION.fullmatch(evidence.get("sourceRevision", ""))), "source evidence mismatch")
    invocation = INVOCATION.fullmatch(evidence.get("sourceInvocation", ""))
    require(evidence.get("signerWorkflow") == SIGNER and invocation is not None, "source evidence signer/invocation mismatch")
    require(evidence.get("sourceRun") == REPOSITORY_URI + "/actions/runs/" + invocation[1], "source evidence build run mismatch")
    require(bool(re.fullmatch(r"[a-f0-9]{64}", evidence.get("verificationOutputSHA256", ""))), "missing verification output digest")
    child = selected_child(index, digest)
    source = content_identity(source_manifest)
    require(source == content_identity(target_manifest), "source/target config or layer digests differ")
    require(isinstance(local_image, list) and len(local_image) == 1, "expected one pulled image")
    image = local_image[0]
    require(image.get("Os") == "linux" and image.get("Architecture") == "amd64" and image.get("Id") == source["config"], "pulled child platform/config mismatch")
    require(bool(DIGEST.fullmatch(target_digest)) and bool(REVISION.fullmatch(promotion_revision)) and bool(re.fullmatch(r"[1-9][0-9]*", promotion_run)), "invalid promotion identity")
    return {"apiVersion": "delivery.re8ch.com/image-promotion/v1alpha1", **{k:v for k,v in evidence.items() if k != "apiVersion"},
            "target": TARGET_REPOSITORY + "@" + target_digest, "targetDigest": target_digest,
            "sourceChildDigest": child, "platform": "linux/amd64", "content": source,
            "promotionRevision": promotion_revision, "promotionRun": REPOSITORY_URI + "/actions/runs/" + promotion_run,
            "identityProof": "exact-config-and-layer-digests", "reusedExistingArtifact": True, "rebuild": False}


def verifier_failure_category(stderr):
    # Only finite labels leave this boundary. Provider/CLI diagnostics may echo
    # URLs, registry credentials or tokens; never print stderr or its excerpts.
    text = stderr[:8192].lower() if isinstance(stderr, str) else ""
    if any(marker in text for marker in ("unknown flag", "unknown shorthand flag", "unknown command", "flag provided but not defined")):
        return "cli_incompatible"
    if any(marker in text for marker in ("http 401", "http 403", "authentication required", "not logged into", "requires authentication", "bad credentials")):
        return "authentication_or_authorization"
    if any(marker in text for marker in ("dial tcp", "no such host", "connection refused", "connection reset", "tls handshake timeout", "context deadline exceeded", "proxyconnect", "i/o timeout")):
        return "network_transport"
    if any(marker in text for marker in ("verification failed", "failed to verify", "no attestations found", "no matching attestations", "certificate identity", "certificate issuer")):
        return "verification_rejected"
    return "unclassified_failure"


def command_json(args):
    # subprocess check=True is part of the verification boundary. A failed gh
    # verifier cannot supply JSON to policy or create an evidence file.
    stage = "attestation" if args[:3] == ["gh", "attestation", "verify"] else "github_metadata"
    try:
        result = subprocess.run(args, check=True, capture_output=True, text=True, timeout=180)
    except subprocess.CalledProcessError as error:
        raise RuntimeError("promotion verifier " + stage + " failed: " + verifier_failure_category(error.stderr)) from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("promotion verifier " + stage + " failed: command_timeout") from None
    except OSError:
        raise RuntimeError("promotion verifier " + stage + " failed: cli_unavailable") from None
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError):
        raise RuntimeError("promotion verifier " + stage + " failed: invalid_json") from None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    verify = commands.add_parser("verify-source")
    verify.add_argument("--digest", required=True)
    verify.add_argument("--output", type=Path, required=True)
    verify.add_argument("--github-output", type=Path, required=True)
    child = commands.add_parser("select-child")
    child.add_argument("--manifest", type=Path, required=True)
    child.add_argument("--digest", required=True)
    receipt = commands.add_parser("receipt")
    for name in ("evidence", "index", "source-manifest", "target-manifest", "local-image"):
        receipt.add_argument("--" + name, type=Path, required=True)
    for name in ("target-digest", "promotion-revision", "promotion-run"):
        receipt.add_argument("--" + name, required=True)
    receipt.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    read = lambda path: json.loads(path.read_text())
    if args.command == "verify-source":
        require(bool(DIGEST.fullmatch(args.digest)), "invalid source digest")
        args.output.unlink(missing_ok=True)
        verified = command_json(["gh", "attestation", "verify", "oci://" + SOURCE_REPOSITORY + "@" + args.digest,
            "--repo", REPOSITORY,
            "--cert-identity", SIGNER, "--cert-oidc-issuer", ISSUER, "--source-ref", SOURCE_REF,
            "--deny-self-hosted-runners", "--predicate-type", "https://slsa.dev/provenance/v1", "--format", "json"])
        def fetch(path, paginate):
            return command_json(["gh", "api", path] + (["--paginate", "--slurp"] if paginate else []))
        evidence = verified_source(verified, args.digest, fetch)
        args.output.write_text(json.dumps(evidence, indent=2) + "\n")
        with args.github_output.open("a") as output:
            output.write("source-revision=" + evidence["sourceRevision"] + "\nbuild-run=" + evidence["sourceRun"] + "\n")
    elif args.command == "select-child":
        print(selected_child(read(args.manifest), args.digest))
    else:
        args.output.unlink(missing_ok=True)
        value = promotion_receipt(read(args.evidence), read(args.index), read(args.source_manifest), read(args.target_manifest), read(args.local_image), args.target_digest, args.promotion_revision, args.promotion_run)
        args.output.write_text(json.dumps(value, indent=2) + "\n")


if __name__ == "__main__":
    main()
