"""Inspect fixed source bytes without a registry, credentials or image execution."""
import importlib.util
import copy
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

import pytest

PATH = Path(__file__).parents[1] / "operations/mcp-conformance/verify-tenant-image-source.py"
spec = importlib.util.spec_from_file_location("tenant_image_source", PATH)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
IMAGE = m.REPOSITORY + "@sha256:" + "a" * 64


def archive(path, content=b"source", kind=tarfile.REGTYPE):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        entry = tarfile.TarInfo(Path(path).name)
        entry.type = kind
        entry.size = len(content) if kind == tarfile.REGTYPE else 0
        entry.linkname = "other-file" if kind in {tarfile.SYMTYPE, tarfile.LNKTYPE} else ""
        tar.addfile(entry, io.BytesIO(content) if entry.size else None)
    return stream.getvalue()


@pytest.fixture
def source_repo(tmp_path, monkeypatch):
    def git(*args):
        return subprocess.check_output(["git", *args], cwd=tmp_path, stderr=subprocess.DEVNULL).decode().strip()
    git("init", "-q")
    git("config", "user.email", "fixture@example.invalid")
    git("config", "user.name", "Fixture")
    content = {}
    for source, destination in m.MAPPINGS:
        target = tmp_path / source
        target.parent.mkdir(parents=True, exist_ok=True)
        content[destination] = (source + "\n").encode()
        target.write_bytes(content[destination])
    dockerfile = tmp_path / m.DOCKERFILE
    dockerfile.write_text("FROM fixture\n" + "\n".join(f"COPY {s} {d}" for s, d in m.MAPPINGS))
    git("add", ".")
    git("-c", "commit.gpgsign=false", "commit", "-qm", "fixture")
    revision = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", revision)
    monkeypatch.chdir(tmp_path)
    return revision, content, git


def test_signed_fixed_image_receipt_and_cleanup(source_repo, monkeypatch, tmp_path):
    revision, contents, _ = source_repo
    real_command, calls = m.command, []
    def boundary(args, **kwargs):
        calls.append(args)
        if args[0] == "git":
            return real_command(args, **kwargs)
        if args[:3] == ["docker", "image", "inspect"]:
            return json.dumps([{"Os": "linux", "Architecture": "amd64", "Id": "sha256:" + "b" * 64, "RepoDigests": [IMAGE]}]).encode()
        if args[:2] == ["docker", "create"]:
            assert "--network" in args and args[args.index("--network") + 1] == "none"
            return b"c" * 64
        return b""
    monkeypatch.setattr(m, "command", boundary)
    # Real subprocess/stream/tar path, with a local fixture CLI instead of a
    # registry or Docker daemon. Other inspection calls remain boundary fakes.
    fixture = tmp_path / "image-files"
    fixture.mkdir()
    for path, content in contents.items():
        (fixture / Path(path).name).write_bytes(archive(path, content))
    binary = tmp_path / "bin"
    binary.mkdir()
    docker = binary / "docker"
    docker.write_text(f"#!{sys.executable}\nimport sys,pathlib\nassert sys.argv[1]=='cp' and sys.argv[3]=='-'\nsys.stdout.buffer.write((pathlib.Path({str(fixture)!r})/pathlib.Path(sys.argv[2]).name).read_bytes())\n")
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary) + os.pathsep + os.environ["PATH"])
    receipt = m.inspect(IMAGE, revision)
    assert receipt["matched"] and len(receipt["files"]) == 18
    assert all(row["expectedSha256"] == row["actualSha256"] for row in receipt["files"])
    assert receipt["sourceRevision"] == revision
    created = next(args for args in calls if args[:2] == ["docker", "create"])
    assert calls[-1] == ["docker", "rm", "--force", "--volumes", created[created.index("--name") + 1]]
    assert not any(args[:2] in (["docker", "run"], ["docker", "start"], ["cosign", "sign"]) for args in calls)
    assert ["cosign", "verify", "--certificate-identity", m.SIGNER, "--certificate-oidc-issuer", m.ISSUER, IMAGE] in calls


@pytest.mark.parametrize("image", ["other.example/repo@sha256:" + "a" * 64, m.REPOSITORY + ":latest", IMAGE + ";id"])
def test_unreviewed_image_never_contacts_registry(image, monkeypatch):
    monkeypatch.setattr(m, "command", lambda *_a, **_k: pytest.fail("invalid input reached dependency"))
    with pytest.raises(m.InspectionError):
        m.inspect(image, "a" * 40)


def test_wrong_source_and_mapping_drift_fail_closed(source_repo):
    revision, contents, git = source_repo
    with pytest.raises(m.InspectionError):
        m.source_bytes("f" * 40)
    expected = m.source_bytes(revision)
    with pytest.raises(m.InspectionError, match="hash mismatch"):
        m.compare_files(expected, lambda path: b"different source")
    with pytest.raises(m.InspectionError, match="mapping requires review"):
        m.validate_copy_map("\n".join(f"COPY {s} {d}" for s, d in m.MAPPINGS[:-1]))


@pytest.mark.parametrize("kind", [tarfile.SYMTYPE, tarfile.LNKTYPE, tarfile.DIRTYPE])
def test_linked_or_nonregular_image_file_rejected(kind):
    path = m.MAPPINGS[0][1]
    with pytest.raises(m.InspectionError, match="regular"):
        m.archive_file(archive(path, kind=kind), path)


def test_missing_oversize_or_wrong_member_rejected():
    path = m.MAPPINGS[0][1]
    for raw in (b"", b"x" * (m.MAX_ARCHIVE + 1), archive("/app/another.py")):
        with pytest.raises(m.InspectionError):
            m.archive_file(raw, path)


def test_source_outside_merged_main_rejected(source_repo):
    revision, contents, git = source_repo
    Path(m.MAPPINGS[0][0]).write_text("unmerged change")
    git("add", ".")
    git("-c", "commit.gpgsign=false", "commit", "-qm", "unmerged")
    with pytest.raises(m.InspectionError):
        m.source_bytes(git("rev-parse", "HEAD"))


def test_git_symlink_source_rejected(source_repo):
    revision, contents, git = source_repo
    path = Path(m.MAPPINGS[0][0])
    path.unlink()
    path.symlink_to("elsewhere")
    git("add", ".")
    git("-c", "commit.gpgsign=false", "commit", "-qm", "linked source")
    revision = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", revision)
    with pytest.raises(m.InspectionError, match="regular Git blob"):
        m.source_bytes(revision)


@pytest.mark.parametrize("failure", ["missing", "symlink", "wrong-source", "lost-create-response"])
def test_failed_inspection_cleans_exact_temporary_container(source_repo, monkeypatch, failure):
    revision, contents, _ = source_repo
    real_command, calls = m.command, []
    def boundary(args, **kwargs):
        calls.append(args)
        if args[0] == "git":
            return real_command(args, **kwargs)
        if args[:3] == ["docker", "image", "inspect"]:
            return json.dumps([{"Os": "linux", "Architecture": "amd64", "Id": "sha256:" + "b" * 64, "RepoDigests": [IMAGE]}]).encode()
        if args[:2] == ["docker", "create"]:
            if failure == "lost-create-response":
                raise m.InspectionError("lost response")
            return b"c" * 64
        return b""
    def read(container, path):
        if failure == "missing":
            raise m.InspectionError("missing file")
        if failure == "symlink":
            return m.archive_file(archive(path, kind=tarfile.SYMTYPE), path)
        return b"different source"
    monkeypatch.setattr(m, "command", boundary)
    monkeypatch.setattr(m, "image_file", read)
    with pytest.raises(m.InspectionError):
        m.inspect(IMAGE, revision)
    created = next(args for args in calls if args[:2] == ["docker", "create"])
    assert calls[-1] == ["docker", "rm", "--force", "--volumes", created[created.index("--name") + 1]]


def test_current_reviewed_source_copy_mapping_has_not_drifted():
    # CI may use a shallow checkout. Review the actual Dockerfile under test;
    # historical commit/ancestor boundaries use the isolated Git fixture above.
    root = PATH.parents[2]
    m.validate_copy_map((root / m.DOCKERFILE).read_text())


def test_hosted_inspection_exception_keeps_exact_read_only_boundary():
    import yaml
    root = PATH.parents[2]
    spec = importlib.util.spec_from_file_location("image_inspection_runner_policy", root / 'tests/check_no_github_hosted_runners.py')
    policy = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(policy)
    path = Path('.github/workflows/tenant-image-source-inspect.yml')
    workflow = yaml.safe_load((root / path).read_text())
    assert workflow['permissions'] == {'contents': 'read'}
    validate, inspect = workflow['jobs']['validate'], workflow['jobs']['inspect']
    assert 'secrets.' not in json.dumps(validate)
    assert policy.reviewed_cloud_job(path, 'validate', validate)
    assert policy.reviewed_cloud_job(path, 'inspect', inspect)
    for name, job in [('validate', validate), ('inspect', inspect)]:
        missing = copy.deepcopy(job)
        missing.pop('permissions')
        assert not policy.reviewed_cloud_job(path, name, missing)
    for name, job, changes in [
        ('validate', validate, [('environment', 'production'), ('permissions', {'contents': 'write'}), ('runs-on', 'ubuntu-latest')]),
        ('inspect', inspect, [('environment', 'other'), ('if', 'true'), ('needs', []), ('permissions', {'packages': 'write'}), ('runs-on', 'ubuntu-latest')]),
    ]:
        for field, value in changes:
            changed = copy.deepcopy(job)
            changed[field] = value
            assert not policy.reviewed_cloud_job(path, name, changed), (name, field)
    assert not policy.reviewed_cloud_job(path, 'unreviewed', inspect)
    assert not policy.reviewed_cloud_job(Path('.github/workflows/unreviewed-inspect.yml'), 'inspect', inspect)
