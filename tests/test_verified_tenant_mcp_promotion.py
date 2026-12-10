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
    with pytest.raises(RuntimeError, match="unclassified_failure"): promotion.main()
    assert not output.exists()


@pytest.mark.parametrize("corrupt_target,daemon_api", [(False, "1.47"), (True, "1.47"), (False, "1.41")])
def test_actual_copy_step_runs_only_pull_tag_push_and_content_proof(tmp_path, corrupt_target, daemon_api):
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
if a[:3]==['buildx','--builder','default']: a=['buildx',*a[3:]]
elif a and a[0]=='buildx': raise SystemExit('inherited builder unavailable in isolated config')
if a[:3]==['buildx','imagetools','inspect']:
 if '--format' in a: print(json.dumps(os.environ['TARGET_DIGEST']))
 elif a[3].endswith(os.environ['SOURCE_DIGEST']): print((root/'index.json').read_text())
 elif a[3].startswith('registry.re8ch.com/'): print((root/'target.json').read_text())
 else: print((root/'manifest.json').read_text())
elif a[:2]==['image','inspect']: print((root/'local.json').read_text())
elif a[0]=='version': print(os.environ['DAEMON_API'])
elif a[0] not in ['pull','tag','push']: raise SystemExit('unexpected command')
''')
    docker.chmod(0o755)
    log = 'import json,os,sys\nfrom pathlib import Path\nroot=Path(os.environ["FIXTURE_ROOT"])\nwith (root/"commands.jsonl").open("a") as f:f.write(json.dumps([Path(sys.argv[0]).name,*sys.argv[1:]])+"\\n")\n'
    fakes = {
        "curl": log + 'out=sys.argv[sys.argv.index("--output")+1]; Path(out).write_bytes(b"crane")\n',
        "sha256sum": log + 'sys.stdin.read()\n',
        "tar": log + 'd=Path(sys.argv[sys.argv.index("-C")+1]); c=d/"crane"; c.write_text("#!/usr/bin/env python3\\n"+' + repr(log) + '); c.chmod(0o755)\n',
    }
    for name, body in fakes.items():
        fake = bin_dir / name; fake.write_text("#!/usr/bin/env python3\n" + body); fake.chmod(0o755)
    timeout = bin_dir / "timeout"; timeout.write_text('#!/bin/sh\nshift; shift; shift; exec "$@"\n'); timeout.chmod(0o755)
    env = {**os.environ, "PATH": str(bin_dir)+os.pathsep+os.environ["PATH"], "FIXTURE_ROOT": str(tmp_path),
           "SOURCE_REPOSITORY": promotion.SOURCE_REPOSITORY, "TARGET_REPOSITORY": promotion.TARGET_REPOSITORY,
           "SOURCE_DIGEST": DIGEST, "TARGET_DIGEST": TARGET, "GITHUB_SHA": PROMOTION, "GITHUB_RUN_ID": "123", "GITHUB_OUTPUT": str(tmp_path/"github-output"), "DAEMON_API": daemon_api, "RUNNER_TEMP": str(tmp_path)}
    result = subprocess.run(["bash", "-c", shell], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == (1 if corrupt_target else 0), result.stderr
    calls = [json.loads(line) for line in (tmp_path/"commands.jsonl").read_text().splitlines()]
    copies = [call for call in calls if call[0] == "crane"]
    manifest_reads = [call for call in calls if call[0] == "buildx"]
    assert len(manifest_reads) == 4
    assert all(call[:5] == ["buildx", "--builder", "default", "imagetools", "inspect"] for call in manifest_reads)
    assert "docker buildx imagetools inspect" not in (ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text()
    assert ["pull", "--platform", "linux/amd64", promotion.SOURCE_REPOSITORY+"@"+CHILD] in calls
    assert ["tag", promotion.SOURCE_REPOSITORY+"@"+CHILD, promotion.TARGET_REPOSITORY+":promotion-123"] in calls
    pushes = [c for c in calls if c[0] == "push"]
    if daemon_api == "1.41":
        # Old daemons (R640 publisher) reject `push --platform` and recompress layers on a plain push,
        # so only the selected single-platform manifest is copied registry-to-registry.
        assert pushes == []
        assert copies == [["crane", "copy", promotion.SOURCE_REPOSITORY+"@"+CHILD, promotion.TARGET_REPOSITORY+":promotion-123"]]
        downloads = [c for c in calls if c[0] == "curl"]
        assert len(downloads) == 1 and "go-containerregistry/releases/download/v0.20.6/" in " ".join(downloads[0])
        assert any(c[0] == "sha256sum" and c[1:] == ["-c"] for c in calls)
    else:
        assert copies == []
        assert pushes == [["push", "--platform", "linux/amd64", promotion.TARGET_REPOSITORY+":promotion-123"]]
    assert not any(c[0] == "build" for c in calls)
    assert not any(c[:3] == ["buildx", "imagetools", "create"] or c[3:5] == ["imagetools", "create"] for c in calls)
    assert all(c[2] == promotion.SOURCE_REPOSITORY+"@"+CHILD for c in copies)  # never the index digest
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

@pytest.mark.parametrize("stderr,category", [
    ("unknown flag: --source-ref private-token", "cli_incompatible"),
    ("HTTP 403 private-token", "authentication_or_authorization"),
    ("dial tcp private-token: i/o timeout", "network_transport"),
    ("failed to verify certificate private-token", "verification_rejected"),
    ("private-token without a known cause", "unclassified_failure"),
])
def test_real_cli_failure_is_finite_and_cannot_supply_success(tmp_path, stderr, category):
    binary = tmp_path / "gh"
    binary.write_text("#!/usr/bin/env python3\nimport sys\nprint('{}')\nsys.stderr.write(" + repr(stderr) + ")\nraise SystemExit(1)\n")
    binary.chmod(0o755)
    output = tmp_path / "source.json"
    output.write_text("stale proof")
    result = subprocess.run([sys.executable, str(ROOT / "operations/releases/verify_tenant_mcp_promotion.py"),
        "verify-source", "--digest", DIGEST, "--output", str(output), "--github-output", str(tmp_path / "github-output")],
        env={**os.environ, "PATH":str(tmp_path)+os.pathsep+os.environ["PATH"]}, capture_output=True, text=True)
    assert result.returncode != 0 and not output.exists()
    assert category in result.stderr and "private-token" not in result.stderr + result.stdout
    assert "HTTP 403" not in result.stderr and "dial tcp" not in result.stderr


def test_cli_timeout_unavailable_and_bad_json_are_finite(monkeypatch):
    for failure, category in [(subprocess.TimeoutExpired(["gh"], 180, stderr="private-token"), "command_timeout"),
                              (FileNotFoundError("private-token"), "cli_unavailable")]:
        def fail(*args, **kwargs): raise failure
        monkeypatch.setattr(promotion.subprocess, "run", fail)
        with pytest.raises(RuntimeError, match=category) as caught:
            promotion.command_json(["gh"])
        assert "private-token" not in str(caught.value)
    monkeypatch.setattr(promotion.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, stdout="private-token"))
    with pytest.raises(RuntimeError, match="invalid_json") as caught:
        promotion.command_json(["gh"])
    assert "private-token" not in str(caught.value)


@pytest.mark.parametrize("failure", ["none", "checksum", "download_timeout"])
def test_pinned_job_cli_installs_only_after_archive_checksum(tmp_path, failure):
    import hashlib
    import io
    import tarfile
    workflow = yaml.safe_load((ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text())
    steps = workflow["jobs"]["promote"]["steps"]
    index = next(i for i,s in enumerate(steps) if s.get("name") == "Install the pinned official verifier CLI")
    assert index < next(i for i,s in enumerate(steps) if s.get("id") == "source")
    assert index < next(i for i,s in enumerate(steps) if s.get("name") == "Authenticate isolated registries")
    script = steps[index]["run"]
    expected = "4c806978ffce1cec70853302a56d70ac6da4f19bae7adca4e1a8ab00633dd91d"
    assert expected in script and "https://github.com/cli/cli/releases/download/v2.103.3/gh_2.103.3_linux_amd64.tar.gz" in script
    assert "--proto '=https' --proto-redir '=https'" in script
    assert "sudo" not in script and "/usr/local/bin" not in script
    archive = tmp_path / "fixture.tar.gz"
    payload = b"#!/bin/sh\necho 'gh version 2.103.3'\n"
    with tarfile.open(archive, "w:gz") as tar:
        member = tarfile.TarInfo("gh_2.103.3_linux_amd64/bin/gh")
        member.size, member.mode = len(payload), 0o755
        tar.addfile(member, io.BytesIO(payload))
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    script = script.replace(expected, digest)
    if failure == "checksum": archive.write_bytes(archive.read_bytes()+b"corruption")
    binary = tmp_path / "bin"; binary.mkdir()
    curl = binary / "curl"
    # Model a slow but progressing transfer requiring eight minutes. The
    # production budget must cover it, remain <= ten minutes, and never retry.
    # This download fixture also rejects HTTP/2 like the observed asset path.
    curl.write_text("#!/usr/bin/env python3\nimport os,shutil,sys\n"
        "a=sys.argv; budget=int(a[a.index('--max-time')+1]); connect=int(a[a.index('--connect-timeout')+1])\n"
        "assert budget <= 600 and connect == 15 and '--retry' not in a\n"
        "if '--http1.1' not in a: sys.stderr.write('curl: (92) HTTP/2 PROTOCOL_ERROR'); raise SystemExit(92)\n"
        "if budget < 480 or os.environ.get('FIXTURE_DOWNLOAD_TIMEOUT')=='1': raise SystemExit(28)\n"
        "shutil.copyfile(os.environ['FIXTURE_ARCHIVE'],a[a.index('--output')+1])\n")
    uname = binary / "uname"
    uname.write_text("#!/bin/sh\nif [ \"$1\" = -s ]; then echo Linux; else echo x86_64; fi\n")
    # Run this Linux job contract on macOS too, without depending on a host
    # sha256sum alias. The fixture still computes/compares actual archive bytes.
    checker = binary / "sha256sum"
    checker.write_text("#!/usr/bin/env python3\nimport hashlib,pathlib,sys\nx=sys.stdin.read().strip().split('  ',1)\nraise SystemExit(0 if hashlib.sha256(pathlib.Path(x[1]).read_bytes()).hexdigest()==x[0] else 1)\n")
    checker.chmod(0o755)
    curl.chmod(0o755); uname.chmod(0o755)
    temp = tmp_path / "runner-temp"; temp.mkdir()
    path_file = tmp_path / "github-path"
    result = subprocess.run(["bash", "-c", script], env={**os.environ, "PATH":str(binary)+os.pathsep+os.environ["PATH"],
        "RUNNER_TEMP":str(temp), "GITHUB_PATH":str(path_file), "FIXTURE_ARCHIVE":str(archive), "FIXTURE_DOWNLOAD_TIMEOUT":"1" if failure == "download_timeout" else "0"}, capture_output=True,text=True)
    assert (result.returncode == 0) == (failure == "none"), result.stderr
    if failure != "none":
        assert not path_file.exists() and not list(temp.glob("*/bin/gh"))
    else:
        installed = Path(path_file.read_text().strip()) / "gh"
        assert installed.is_relative_to(temp) and installed.read_bytes() == payload
        assert "gh version 2.103.3" in result.stdout


def test_failed_copy_retains_only_already_verified_source_evidence():
    workflow = yaml.safe_load((ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text())
    steps = workflow["jobs"]["promote"]["steps"]
    failed = next(step for step in steps if step.get("name") == "Retain verified source evidence after a failed copy")
    success = next(step for step in steps if step.get("uses", "").startswith("actions/upload-artifact") and "tenant-mcp-harbor-promotion" in step["with"]["name"])
    assert failed["if"] == "failure() && inputs.execute && steps.source.outcome == 'success'"
    assert failed["uses"] == success["uses"] == "actions/upload-artifact@043fb46d1a93c77aae656e7c1c64a875d1fc6a0a"
    assert failed["with"] == {"name":"source-evidence-only-failed-${{ github.run_id }}", "path":"source-evidence.json", "retention-days":30, "if-no-files-found":"error"}
    assert success["with"]["path"].split() == ["tenant-mcp-harbor-promotion.json", "source-evidence.json"]
    assert "continue-on-error" not in failed and "continue-on-error" not in workflow["jobs"]["promote"]
    assert steps.index(failed) < next(i for i,step in enumerate(steps) if step.get("name") == "Remove temporary registry authorization")


@pytest.mark.parametrize("phase", ["before_prepare", "validate_failed", "authenticated"])
def test_registry_config_lifecycle_never_cleans_ambient_credentials(tmp_path, phase):
    steps = yaml.safe_load((ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text())["jobs"]["promote"]["steps"]
    named = {step.get("name"):step for step in steps}
    prepare = named["Prepare isolated registry client configuration"]["run"]
    validate = named["Validate immutable source against reviewed promotion lock"]["run"]
    authenticate = named["Authenticate isolated registries"]["run"]
    cleanup = named["Remove temporary registry authorization"]["run"]
    assert next(i for i,s in enumerate(steps) if s.get("name") == "Prepare isolated registry client configuration") < next(i for i,s in enumerate(steps) if s.get("name") == "Validate immutable source against reviewed promotion lock")
    ambient = tmp_path / "host-docker"; ambient.mkdir()
    sentinel = ambient / "config.json"; sentinel.write_text("host-credential-sentinel")
    runner = tmp_path / "runner"; runner.mkdir()
    private = runner / "tenant-mcp-promotion-docker"
    github_env = tmp_path / "github-env"
    binary = tmp_path / "bin"; binary.mkdir()
    docker = binary / "docker"
    docker.write_text("#!/usr/bin/env python3\n" + '''import json,os,sys
from pathlib import Path
a=sys.argv[1:]; config=Path(os.environ['DOCKER_CONFIG']); expected=Path(os.environ['EXPECTED_PRIVATE'])
assert config==expected and config.stat().st_mode & 0o777 == 0o700
if a[:5]==['buildx','--builder','default','imagetools','inspect']:
 assert not (config/'config.json').exists()
 Path(os.environ['OBSERVED_EMPTY']).write_text('source read used empty isolated config')
 raise SystemExit(1 if os.environ['FIXTURE_PHASE']=='validate_failed' else 0)
if a and a[0]=='login':
 sys.stdin.read()
 (config/'config.json').write_text(json.dumps({'auths':{'fixture':'private-only'}}))
else: raise SystemExit('unexpected command')
''')
    docker.chmod(0o755)
    timeout = binary / "timeout"; timeout.write_text('#!/bin/sh\nshift; shift; shift; exec "$@"\n'); timeout.chmod(0o755)
    desired = tmp_path / "operations/releases/tenant-mcp-image.yaml"; desired.parent.mkdir(parents=True)
    desired.write_text(yaml.safe_dump({"spec":{"source":promotion.SOURCE_REPOSITORY+"@"+DIGEST}}))
    observed = tmp_path / "observed-empty"
    env = {**os.environ,"PATH":str(binary)+os.pathsep+os.environ["PATH"],"RUNNER_TEMP":str(runner),"DOCKER_CONFIG":str(ambient),
           "GITHUB_ENV":str(github_env),"SOURCE_DIGEST":DIGEST,"SOURCE_REPOSITORY":promotion.SOURCE_REPOSITORY,"FIXTURE_PHASE":phase,
           "EXPECTED_PRIVATE":str(private),"OBSERVED_EMPTY":str(observed),"GHCR_TOKEN":"fake-token","GHCR_USERNAME":"fixture",
           "HARBOR_PASSWORD":"fake-password","HARBOR_USERNAME":"fixture"}
    def shell(script, current):
        return subprocess.run(["bash","-c",script],cwd=tmp_path,env=current,capture_output=True,text=True)
    if phase != "before_prepare":
        prepared = shell(prepare,env); assert prepared.returncode == 0, prepared.stderr
        isolated = github_env.read_text().strip().split("=",1)[1]
        current = {**env,"DOCKER_CONFIG":isolated}
        checked = shell(validate,current)
        assert observed.exists() and (checked.returncode == 0) == (phase == "authenticated"), checked.stderr
        assert not (private / "config.json").exists()
        if phase == "authenticated":
            logged = shell(authenticate,current); assert logged.returncode == 0, logged.stderr
            assert (private / "config.json").exists()
    # Even a stale/injected ambient DOCKER_CONFIG must not redirect cleanup.
    cleaned = shell(cleanup,env); assert cleaned.returncode == 0, cleaned.stderr
    assert sentinel.read_text() == "host-credential-sentinel"
    assert not (private / "config.json").exists()


@pytest.mark.parametrize("unsafe", ["unset", "root", "symlink"])
def test_registry_cleanup_rejects_unsafe_private_root_without_touching_host(tmp_path, unsafe):
    steps = yaml.safe_load((ROOT / ".github/workflows/tenant-mcp-harbor-promote.yml").read_text())["jobs"]["promote"]["steps"]
    script = next(step["run"] for step in steps if step.get("name") == "Remove temporary registry authorization")
    host = tmp_path / "host"; host.mkdir(); sentinel = host / "config.json"; sentinel.write_text("keep")
    runner = tmp_path / "runner"; runner.mkdir()
    env = {**os.environ,"DOCKER_CONFIG":str(host)}
    if unsafe == "unset": env.pop("RUNNER_TEMP",None)
    elif unsafe == "root": env["RUNNER_TEMP"] = "/"
    else:
        env["RUNNER_TEMP"] = str(runner)
        (runner / "tenant-mcp-promotion-docker").symlink_to(host,target_is_directory=True)
    result = subprocess.run(["bash","-c",script],env=env,capture_output=True,text=True)
    assert result.returncode != 0
    assert sentinel.read_text() == "keep"
