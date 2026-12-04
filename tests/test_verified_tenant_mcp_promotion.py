import copy
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest
import yaml

ROOT = Path(__file__).parents[1]
FIXTURE = ROOT / "tests/fixtures/tenant_mcp_promotion"
SPEC = importlib.util.spec_from_file_location("tenant_promotion", ROOT / "operations/releases/verify_tenant_mcp_promotion.py")
promotion = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(promotion)
DIGEST = "sha256:9d61353a1ecdfbadbf0618f65c68fcd0994a53421e2b6b535e9bce6f87e62e0b"
SOURCE = "6b832b03c9017f8492a9b27b3e6b60fbfc562831"
CHILD = "sha256:" + "a" * 64
CONFIG = "sha256:" + "b" * 64
LAYER = "sha256:" + "c" * 64
TARGET = "sha256:" + "d" * 64
PROMOTION = "e" * 40


def fixture():
    return tuple(json.loads((FIXTURE / path).read_text()) for path in ("gh-verified.json", "run.json", "jobs.json"))


def fetcher(run, jobs):
    def fetch(path, paginated):
        assert path.startswith("repos/re8ch/service-backend/actions/runs/47377616748/attempts/1")
        assert paginated == ("/jobs?" in path)
        return jobs if paginated else run
    return fetch


def test_native_cli_verified_certificate_not_predicate_defines_source():
    verified, run, jobs = fixture()
    verified[0]["verificationResult"]["statement"]["predicate"]["buildDefinition"]["resolvedDependencies"][0]["digest"]["gitCommit"] = PROMOTION
    verified[0]["attestation"] = {"unverifiedSourceRevision": PROMOTION}
    result = promotion.verified_source(verified, DIGEST, fetcher(run, jobs))
    assert result["sourceRevision"] == SOURCE != PROMOTION
    assert result["sourceInvocation"].endswith("/47377616748/attempts/1")


@pytest.mark.parametrize("case", ["subject", "subject_repository", "signer", "issuer", "repository", "source_ref", "source_sha", "all_certificate_shas", "run_invocation", "run_sha", "run_repo", "run_workflow", "run_attempt", "skipped_release", "missing_release", "build_step_skipped", "attest_step_skipped", "incomplete_jobs", "unverified_bundle"])
def test_wrong_or_unproved_provenance_fails_closed(case):
    verified, run, jobs = fixture()
    certificate = verified[0]["verificationResult"]["signature"]["certificate"]
    if case == "subject": verified[0]["verificationResult"]["statement"]["subject"][0]["digest"]["sha256"] = "f" * 64
    if case == "subject_repository": verified[0]["verificationResult"]["statement"]["subject"][0]["name"] = "ghcr.io/other/repository"
    if case == "all_certificate_shas":
        for key in ["sourceRepositoryDigest", "buildSignerDigest", "buildConfigDigest", "githubWorkflowSHA"]: certificate[key] = PROMOTION
    if case == "run_invocation": certificate["runInvocationURI"] = "https://github.com/other/repository/actions/runs/1/attempts/1"
    if case == "signer": certificate["buildSignerURI"] = "https://github.com/other/workflow"
    if case == "issuer": certificate["issuer"] = "https://unreviewed.invalid"
    if case == "repository": certificate["sourceRepositoryURI"] = "https://github.com/other/repository"
    if case == "source_ref": certificate["sourceRepositoryRef"] = "refs/heads/feature"
    if case == "source_sha": certificate["sourceRepositoryDigest"] = PROMOTION
    if case == "run_sha": run["head_sha"] = PROMOTION
    if case == "run_repo": run["repository"]["id"] = 1
    if case == "run_workflow": run["path"] = ".github/workflows/unreviewed.yml"
    if case == "run_attempt": run["run_attempt"] = 2
    release = next(j for j in jobs[0]["jobs"] if j["name"] == "release")
    finalize = next(j for j in jobs[0]["jobs"] if j["name"] == "finalize")
    if case == "skipped_release": release["conclusion"] = "skipped"
    if case == "missing_release": jobs[0]["jobs"].remove(release); jobs[0]["total_count"] -= 1
    if case == "build_step_skipped": release["steps"][0]["conclusion"] = "skipped"
    if case == "attest_step_skipped": finalize["steps"][0]["conclusion"] = "skipped"
    if case == "incomplete_jobs": jobs[0]["total_count"] += 1
    if case == "unverified_bundle": verified = [{"attestation": verified[0]}]
    with pytest.raises(ValueError, match="no verified fresh build"):
        promotion.verified_source(verified, DIGEST, fetcher(run, jobs))


def test_fresh_manual_build_and_in_progress_finalizer_are_valid():
    verified, run, jobs = fixture()
    run.update(event="workflow_dispatch", status="in_progress", conclusion=None)
    certificate = verified[0]["verificationResult"]["signature"]["certificate"]
    certificate.update(buildTrigger="workflow_dispatch", githubWorkflowTrigger="workflow_dispatch")
    finalizer = next(j for j in jobs[0]["jobs"] if j["name"] == "finalize")
    finalizer.update(status="in_progress", conclusion=None)
    assert promotion.verified_source(verified, DIGEST, fetcher(run, jobs))["sourceRevision"] == SOURCE
    # Successful finalize of reuse is not proof that this attempt built its subject.
    next(j for j in jobs[0]["jobs"] if j["name"] == "release")["conclusion"] = "skipped"
    with pytest.raises(ValueError): promotion.verified_source(verified, DIGEST, fetcher(run, jobs))


def manifests():
    index = {"schemaVersion": 2, "manifests": [
        {"digest": CHILD, "platform": {"os": "linux", "architecture": "amd64"}},
        {"digest": "sha256:" + "f" * 64, "platform": {"os": "unknown", "architecture": "unknown"}},
    ]}
    manifest = {"schemaVersion": 2, "config": {"digest": CONFIG}, "layers": [{"digest": LAYER}]}
    local = [{"Os": "linux", "Architecture": "amd64", "Id": CONFIG}]
    return index, manifest, local


def evidence():
    verified, run, jobs = fixture()
    return promotion.verified_source(verified, DIGEST, fetcher(run, jobs))


def test_content_proof_retains_binary_source_and_separate_promotion_revision():
    index, manifest, local = manifests()
    receipt = promotion.promotion_receipt(evidence(), index, manifest, manifest, local, TARGET, PROMOTION, "123")
    assert receipt["sourceDigest"] == DIGEST and receipt["sourceChildDigest"] == CHILD
    assert receipt["sourceRevision"] == SOURCE and receipt["promotionRevision"] == PROMOTION
    assert receipt["content"] == {"config": CONFIG, "layers": [LAYER]}
    assert receipt["rebuild"] is False and receipt["platform"] == "linux/amd64"


@pytest.mark.parametrize("case", ["multiple_children", "missing_child", "target_index", "config", "layer", "layer_order", "platform", "local_config"])
def test_copy_identity_mismatch_is_rejected(case):
    index, manifest, local = manifests(); target = copy.deepcopy(manifest)
    if case == "multiple_children": index["manifests"].append(copy.deepcopy(index["manifests"][0]))
    if case == "missing_child": index["manifests"] = index["manifests"][1:]
    if case == "target_index": target = index
    if case == "config": target["config"]["digest"] = TARGET
    if case == "layer": target["layers"][0]["digest"] = TARGET
    if case == "layer_order": manifest["layers"].append({"digest": TARGET}); target["layers"] = list(reversed(manifest["layers"]))
    if case == "platform": local[0]["Architecture"] = "arm64"
    if case == "local_config": local[0]["Id"] = TARGET
    with pytest.raises(ValueError): promotion.promotion_receipt(evidence(), index, manifest, target, local, TARGET, PROMOTION, "123")


def test_runtime_uses_successful_crypto_verifier_before_policy(monkeypatch, tmp_path):
    verified, run, jobs = fixture(); calls = []
    def execute(args, **kwargs):
        assert kwargs["check"] is True
        calls.append(args)
        if args[:3] == ["gh", "attestation", "verify"]:
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(verified))
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(jobs if "/jobs?" in args[2] else run))
    monkeypatch.setattr(promotion.subprocess, "run", execute)
    output = tmp_path / "source.json"; github_output = tmp_path / "github-output"
    monkeypatch.setattr(sys, "argv", ["helper", "verify-source", "--digest", DIGEST, "--output", str(output), "--github-output", str(github_output)])
    promotion.main()
    assert json.loads(output.read_text())["sourceRevision"] == SOURCE
    assert "--cert-identity" in calls[0] and promotion.SIGNER in calls[0]
    assert "--source-ref" in calls[0]
    # gh treats --cert-identity and --signer-workflow as mutually exclusive.
    # The exact identity plus certificate-field policy already pins the signer.
    assert "--signer-workflow" not in calls[0] and "--cert-identity-regex" not in calls[0]
    assert "--cert-oidc-issuer" in calls[0] and "--deny-self-hosted-runners" in calls[0]
    assert "--paginate" in calls[-1] and "--slurp" in calls[-1]
    def fail(*args, **kwargs): raise subprocess.CalledProcessError(1, ["gh", "attestation", "verify"])
    monkeypatch.setattr(promotion.subprocess, "run", fail)
    with pytest.raises(subprocess.CalledProcessError): promotion.main()
    assert not output.exists()


@pytest.mark.parametrize("corrupt_target", [False, True])
def test_actual_copy_step_runs_only_pull_tag_push_and_content_proof(tmp_path, corrupt_target):
    workflow = yaml.safe_load((ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text())
    shell = next(s["run"] for s in workflow["jobs"]["promote"]["steps"] if s.get("id") == "promotion")
    helper = tmp_path / "operations/releases/verify_tenant_mcp_promotion.py"
    helper.parent.mkdir(parents=True); shutil.copyfile(ROOT / "operations/releases/verify_tenant_mcp_promotion.py", helper)
    index, manifest, local = manifests(); target = copy.deepcopy(manifest)
    if corrupt_target: target["layers"][0]["digest"] = TARGET
    for name, value in [("index", index), ("manifest", manifest), ("target", target), ("local", local)]:
        (tmp_path / (name+".json")).write_text(json.dumps(value))
    (tmp_path / "source-evidence.json").write_text(json.dumps(evidence()))
    bin_dir = tmp_path / "bin"; bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text("#!/usr/bin/env python3\n" + '''import json,os,sys
from pathlib import Path
a=sys.argv[1:];root=Path(os.environ['FIXTURE_ROOT'])
with (root/'commands.jsonl').open('a') as f:f.write(json.dumps(a)+'\\n')
if a[:3]==['buildx','imagetools','inspect']:
 if '--format' in a: print(json.dumps(os.environ['TARGET_DIGEST']))
 elif a[3].endswith(os.environ['SOURCE_DIGEST']): print((root/'index.json').read_text())
 elif a[3].startswith('registry.re8ch.com/'): print((root/'target.json').read_text())
 else: print((root/'manifest.json').read_text())
elif a[:2]==['image','inspect']: print((root/'local.json').read_text())
elif a[0] not in ['pull','tag','push']: raise SystemExit('unexpected command')
''')
    docker.chmod(0o755)
    timeout = bin_dir / "timeout"; timeout.write_text('#!/bin/sh\nshift; shift; shift; exec "$@"\n'); timeout.chmod(0o755)
    env = {**os.environ, "PATH": str(bin_dir)+os.pathsep+os.environ["PATH"], "FIXTURE_ROOT": str(tmp_path),
           "SOURCE_REPOSITORY": promotion.SOURCE_REPOSITORY, "TARGET_REPOSITORY": promotion.TARGET_REPOSITORY,
           "SOURCE_DIGEST": DIGEST, "TARGET_DIGEST": TARGET, "GITHUB_SHA": PROMOTION, "GITHUB_RUN_ID": "123", "GITHUB_OUTPUT": str(tmp_path/"github-output")}
    result = subprocess.run(["bash", "-c", shell], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == (1 if corrupt_target else 0), result.stderr
    calls = [json.loads(line) for line in (tmp_path/"commands.jsonl").read_text().splitlines()]
    assert ["pull", "--platform", "linux/amd64", promotion.SOURCE_REPOSITORY+"@"+CHILD] in calls
    assert ["tag", promotion.SOURCE_REPOSITORY+"@"+CHILD, promotion.TARGET_REPOSITORY+":promotion-123"] in calls
    assert ["push", "--platform", "linux/amd64", promotion.TARGET_REPOSITORY+":promotion-123"] in calls
    assert not any(c[:3] == ["buildx", "imagetools", "create"] or c[0] == "build" for c in calls)
    receipt = tmp_path/"tenant-mcp-harbor-promotion.json"
    if corrupt_target: assert not receipt.exists()
    else: assert json.loads(receipt.read_text())["sourceRevision"] == SOURCE


def test_an_original_fresh_proof_can_validate_when_a_reuse_attestation_cannot():
    verified, run, jobs = fixture()
    reused = copy.deepcopy(verified[0])
    certificate = reused["verificationResult"]["signature"]["certificate"]
    for key in ["sourceRepositoryDigest", "buildSignerDigest", "buildConfigDigest", "githubWorkflowSHA"]: certificate[key] = PROMOTION
    certificate["runInvocationURI"] = promotion.REPOSITORY_URI + "/actions/runs/999/attempts/1"
    reused_run = copy.deepcopy(run); reused_run.update(id=999, head_sha=PROMOTION)
    reused_jobs = copy.deepcopy(jobs)
    for job in reused_jobs[0]["jobs"]:
        job.update(run_id=999, head_sha=PROMOTION)
        if job["name"] == "release": job["conclusion"] = "skipped"
    def fetch(path, paginated):
        if "/runs/999/" in path: return reused_jobs if paginated else reused_run
        return jobs if paginated else run
    assert promotion.verified_source([reused, *verified], DIGEST, fetch)["sourceRevision"] == SOURCE
    with pytest.raises(ValueError): promotion.verified_source([reused], DIGEST, fetch)


@pytest.mark.parametrize("field,value", [("signerWorkflow", "other"), ("sourceRun", "https://github.com/other/run"), ("sourceInvocation", "unproved"), ("verificationOutputSHA256", "")])
def test_receipt_rejects_mismatched_verified_source_binding(field, value):
    source = evidence(); source[field] = value
    index, manifest, local = manifests()
    with pytest.raises(ValueError): promotion.promotion_receipt(source, index, manifest, manifest, local, TARGET, PROMOTION, "123")
