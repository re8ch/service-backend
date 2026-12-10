"""Desired-state guards for the activated private domain OCI inventories."""
from pathlib import Path
import importlib.util
import copy
import re
import yaml

ROOT = Path(__file__).resolve().parents[1]


def test_active_sources_are_private_verified_and_digest_locked():
    entries = yaml.safe_load((ROOT / "operations/releases/active.yaml").read_text())["modules"]
    root = yaml.safe_load((ROOT / "clusters/re8ch/kustomization.yaml").read_text())
    children = list(yaml.safe_load_all((ROOT / "platform/observability-source/source.yaml").read_text()))
    names = set()
    for entry in entries:
        module = entry["module"]
        slug = module.replace("/", "-")
        release = yaml.safe_load((ROOT / f"releases/{slug}.yaml").read_text())
        documents = list(yaml.safe_load_all((ROOT / f"clusters/re8ch/domain-sources/{slug}.yaml").read_text()))
        source = documents[0]
        assert source["kind"] == "OCIRepository"
        assert source["metadata"]["name"] not in names
        names.add(source["metadata"]["name"])
        assert source["spec"]["secretRef"] == {"name": "gitops-oci-reader"}
        assert source["spec"]["ref"] == {"digest": release["bundle"]["digest"]}
        assert source["spec"]["url"] == release["bundle"]["url"]
        if release["bundle"]["signature"] == "github-attestation":
            assert "verify" not in source["spec"]
            assert source["metadata"]["annotations"]["delivery.re8ch.com/attestation"] == "github-native"
        else:
            assert source["spec"]["verify"]["provider"] == "cosign"
            assert source["spec"]["verify"]["matchOIDCIdentity"] == [{
                "issuer": "^" + re.escape(release["bundle"]["issuer"]) + "$",
                "subject": "^" + re.escape(release["bundle"]["identity"]) + "$",
            }]
        trusted = yaml.safe_load((ROOT / "operations/releases/publishers.yaml").read_text())["modules"][module]
        assert trusted == {"issuer": release["bundle"]["issuer"], "identity": release["bundle"]["identity"]}
        reconciliation = next(doc for doc in children if doc["metadata"]["name"] == entry["name"]) if entry.get("name") else documents[1]
        fallback = reconciliation["metadata"].get("annotations", {}).get("delivery.re8ch.com/source-mode")
        if fallback == "git-fallback":
            assert module == "platform/headlamp"
            assert reconciliation["spec"]["sourceRef"] == {"kind": "GitRepository", "name": "service-backend"}
            assert reconciliation["spec"]["path"] == "./platform/headlamp"
        else:
            assert reconciliation["spec"]["sourceRef"] == {"kind": "OCIRepository", "name": source["metadata"]["name"]}
            assert reconciliation["spec"]["path"] == "./"
        assert reconciliation["spec"]["decryption"] == {"provider": "sops", "secretRef": {"name": "sops-age"}}
        assert reconciliation["spec"]["prune"] is False
        if entry.get("name"):
            assert reconciliation["spec"].get("suspend", False) == entry["suspend"]
            assert reconciliation["spec"]["timeout"] == entry["timeout"]
        else:
            assert reconciliation["spec"]["wait"] is False
            assert all((ROOT / "clusters/re8ch" / ref).resolve() != ROOT / module for ref in root["resources"])
    if entries:
        assert "domain-sources" in root["resources"]
        assert "flux-system/gitops-oci-reader.sops.yaml" in root["resources"]


def test_promotion_keeps_source_auth_verification_and_reconciliation_specs(tmp_path):
    entries = yaml.safe_load((ROOT / "operations/releases/active.yaml").read_text())["modules"]
    if not entries:
        return
    spec = importlib.util.spec_from_file_location("promotion_guard", ROOT / "operations/releases/promote.py")
    promotion = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(promotion)
    module = next(entry["module"] for entry in entries if not entry.get("name"))
    filename = module.replace("/", "-") + ".yaml"
    original = yaml.safe_load((ROOT / "releases" / filename).read_text())
    release = copy.deepcopy(original)
    allocator_spec = importlib.util.spec_from_file_location("guard_names", ROOT / "operations/releases/allocate_codename.py")
    allocator = importlib.util.module_from_spec(allocator_spec)
    allocator_spec.loader.exec_module(allocator)
    state = yaml.safe_load((ROOT / "operations/releases/codenames.yaml").read_text())
    quarantined = allocator.proposed(module, state)
    state["modules"][module]["releases"].append({"codename": quarantined, "digest": "sha256:" + "2" * 64, "quarantined": "missing-or-invalid-signature"})
    release["codename"] = allocator.proposed(module, state)
    release["bundle"]["digest"] = "sha256:" + "1" * 64
    state["modules"][module]["releases"].append({"codename": release["codename"], "digest": release["bundle"]["digest"]})
    (tmp_path / "releases").mkdir()
    (tmp_path / "releases" / filename).write_text(yaml.safe_dump(release))
    (tmp_path / "codenames.yaml").write_text(yaml.safe_dump(state))
    changed = dict(promotion.changes(tmp_path))
    source_path = "clusters/re8ch/domain-sources/" + filename
    assert set(changed) == {source_path, "releases/" + filename, "operations/releases/codenames.yaml"}
    before = list(yaml.safe_load_all((ROOT / source_path).read_text()))
    after = list(yaml.safe_load_all(changed[source_path]))
    before[0]["spec"]["ref"] = after[0]["spec"]["ref"]
    for document in before:
        document["metadata"]["annotations"]["delivery.re8ch.com/codename"] = release["codename"]
    assert before == after


def test_promotion_reuses_one_traceable_pull_request():
    spec = importlib.util.spec_from_file_location("promotion_singleton", ROOT / "operations/releases/promote.py")
    promotion = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(promotion)
    assert promotion.BRANCH == "codex/promote-domain-current"
    assert promotion.TITLE == "chore(gitops): promote attested domain OCI digests"
    assert f"Closes #{promotion.FACTOR_ISSUE}" in promotion.BODY


def _promotion_with_fake_refs(existing):
    spec = importlib.util.spec_from_file_location("promotion_refs", ROOT / "operations/releases/promote.py")
    promotion = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(promotion)
    calls = []

    def api(path, body=None, method=None):
        calls.append((method or ("POST" if body is not None else "GET"), path, body))
        if path.endswith("/git/ref/heads/" + promotion.BRANCH) and not existing:
            raise promotion.urllib.error.HTTPError(path, 404, "Not Found", {}, None)
        if method == "PATCH" and not existing:
            raise promotion.urllib.error.HTTPError(path, 422, "Reference does not exist", {}, None)
        return {}

    promotion.api = api
    return promotion, calls


def test_promotion_recreates_branch_deleted_after_previous_merge():
    promotion, calls = _promotion_with_fake_refs(existing=False)
    promotion.reset_promotion_branch("a" * 40)
    assert calls[-1] == ("POST", "repos/re8ch/service-backend/git/refs",
                         {"ref": "refs/heads/" + promotion.BRANCH, "sha": "a" * 40})
    assert not any(method == "PATCH" for method, _, _ in calls)


def test_promotion_force_resets_existing_branch_to_main():
    promotion, calls = _promotion_with_fake_refs(existing=True)
    promotion.reset_promotion_branch("b" * 40)
    assert calls[-1] == ("PATCH", "repos/re8ch/service-backend/git/refs/heads/" + promotion.BRANCH,
                         {"sha": "b" * 40, "force": True})


def test_local_chart_edits_select_only_their_deployable_owner():
    spec = importlib.util.spec_from_file_location("chart_impact_guard", ROOT / "operations/ci/impact.py")
    impact = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(impact)
    plan = impact.select(["clusters/re8ch/charts/runtime-anatomy/templates/deployment.yaml"])
    assert plan["full"] is False
    assert plan["roots"] == ["platform/runtime-anatomy"]
