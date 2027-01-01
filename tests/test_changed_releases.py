from pathlib import Path
import subprocess
import sys

import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/releases"))

import changed_releases  # noqa: E402
import main_domain_profile  # noqa: E402

CONTRACT = "contract.yaml"


def checkout(path, rendered, prune=True):
    path.mkdir()
    (path / CONTRACT).write_text(yaml.safe_dump(
        {"spec": {"source": {"path": "app"}, "lifecycle": {"prune": prune}}}))
    (path / "rendered").write_text(rendered)
    return path


def renderer(root, source):
    assert source == "app"
    if (root / "rendered").read_text() == "broken":
        raise subprocess.CalledProcessError(1, "kubectl")
    return (root / "rendered").read_bytes()


def select(base, head):
    return changed_releases.changed(base, head, [CONTRACT], renderer)


def test_only_desired_state_changes_select_a_release(tmp_path):
    head = checkout(tmp_path / "head", "image: new")
    assert select(checkout(tmp_path / "same", "image: new"), head) == []
    assert select(checkout(tmp_path / "image", "image: old"), head) == [CONTRACT]
    assert select(checkout(tmp_path / "contract", "image: new", prune=False), head) == [CONTRACT]


def test_new_release_is_selected_but_a_broken_head_fails(tmp_path):
    head = checkout(tmp_path / "head", "image: new")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert select(empty, head) == [CONTRACT]
    try:
        select(head, checkout(tmp_path / "bad", "broken"))
    except subprocess.CalledProcessError:
        return
    raise AssertionError("an unrenderable head must fail the run")


def test_catalog_admission_and_retired_releases_never_release_on_merge():
    names = {Path(contract).stem for contract in changed_releases.automatic_contracts()}
    assert names
    assert "main-commerce-billing-customer-catalog" not in names
    assert "main-tenant-runtime-platform-bootstrap-admission" not in names
    assert not names & set(main_domain_profile.retired_releases())


def test_workflow_dispatches_without_cluster_identity_or_overrides():
    path = ROOT / ".github/workflows/main-domain-auto-release.yml"
    workflow = yaml.safe_load(path.read_text())
    assert workflow.get("on", workflow.get(True)) == {"push": {"branches": ["main"]}}
    assert "concurrency" not in workflow
    job = workflow["jobs"]["dispatch"]
    assert job["permissions"] == {"contents": "read", "actions": "write"}
    assert "environment" not in job
    run = job["steps"][-1]["run"]
    assert "-f mode=publish -f execute=true" in run
    assert "reviewed_takeover" not in run and "reuse" not in run.replace("reset and reuse", "")
