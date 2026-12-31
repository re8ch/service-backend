from pathlib import Path
import json
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/releases"))
import kubevirt_initial as kv
import platform_root_initial as initial


def test_fixed_inventory_and_lifecycle():
    assert set(kv.PROFILES) - {kv.PLACEMENT} <= initial.CREATE_ONLY_PROFILES
    for profile in kv.PROFILES:
        assert initial.EXACT_APPROVALS[profile] == "issue://re8ch/service-backend/6065"
        spec = initial.contract(profile)["spec"]
        assert spec["authorization"]["forceConflictObjects"] == ([kv.DEPLOYMENT] if profile == kv.PLACEMENT else [])
        assert spec["authorization"]["allowClusterScoped"] == (profile in {kv.FOUNDATION, kv.OPERATOR})
        assert not spec["lifecycle"]["prune"]
        assert not spec["lifecycle"]["deletionAllowlist"]
    assert [s["name"] for s in initial.contract(kv.OPERATOR)["spec"]["lifecycle"]["stages"]] == [
        "cluster-rbac", "runtime", "health-acceptance"]
    docs = kv.objects(kv.OPERATOR)
    assert len(docs) == 6
    assert not any("aggregationRule" in d or any("aggregate-to-" in k for k in d["metadata"].get("labels", {}))
                   for d in docs)
    for binding in [d for d in docs if d["kind"].endswith("Binding")]:
        assert binding["subjects"] == [{"kind": "ServiceAccount", "name": "kubevirt-operator", "namespace": "kubevirt"}]
    pod = docs[-1]["spec"]["template"]["spec"]
    selector = pod["nodeSelector"]
    assert selector[kv.PILOT] == "enabled"
    env = {e["name"]: e["value"] for e in pod["containers"][0]["env"] if e["name"].endswith("_IMAGE")}
    assert len(env) == 11 and all("@sha256:" in img for img in env.values())
    assert env["VIRT_OPERATOR_IMAGE"] == pod["containers"][0]["image"]
    spec = kv.objects(kv.INSTALL)[0]["spec"]
    for field in ("infra", "workloads", "synchronizationPlacement"):
        assert spec[field]["nodePlacement"]["nodeSelector"] == selector
    config = spec["configuration"]["developerConfiguration"]
    assert config["nodeSelectors"] == selector and config["useEmulation"] is False


def fake(items):
    def command(args):
        assert args[:2] == ["kubectl", "get"]
        return SimpleNamespace(stdout=json.dumps({"items": items}))
    return SimpleNamespace(command=command)


MANAGER = "re8ch-release/platform-root-" + kv.FOUNDATION


def ready_node():
    name = kv.pilot_identity()["metadata"]["name"]
    return {"metadata": {"name": name, "uid": "uid", "resourceVersion": "12",
                         "labels": {"kubernetes.io/os": "linux", "kubernetes.io/arch": "amd64",
                                    "kubernetes.io/hostname": name}},
            "spec": {}, "status": {"conditions": [{"type": "Ready", "status": "True"}]}}


def bind(node):
    node["metadata"]["labels"][kv.PILOT] = "enabled"
    node["metadata"]["managedFields"] = [{"manager": MANAGER, "operation": "Apply", "fieldsV1": {
        "f:metadata": {"f:labels": {"f:" + kv.PILOT: {}}}}}]


def test_exact_window_and_unique_node(tmp_path):
    node = ready_node()
    with pytest.raises(ValueError, match="window"):
        kv.dependencies(None, kv.FOUNDATION, "wrong", tmp_path, None, None)
    with pytest.raises(ValueError, match="exactly one"):
        kv.pilot(fake([node, node]))
    assert kv.dependencies(fake([node]), kv.FOUNDATION, kv.WINDOW, tmp_path, None, None) == {"nodeUID": "uid"}
    bind(node)
    with pytest.raises(ValueError, match="exclusive"):
        kv.pilot(fake([node]), unbound=True)
    with pytest.raises(FileNotFoundError):
        kv.dependencies(fake([node]), kv.OPERATOR, kv.WINDOW, tmp_path, None, None)
    node["spec"]["unschedulable"] = True
    with pytest.raises(ValueError, match="unavailable"):
        kv.pilot(fake([node]))


def test_prebound_operator_rejected():
    binding = {"metadata": {"namespace": "other"}, "roleRef": {"kind": "ClusterRole", "name": "kubevirt-operator"}}
    with pytest.raises(ValueError, match="already referenced"):
        kv.reject_existing_authority(fake([binding]))
    binding["roleRef"]["name"] = "other"
    binding["subjects"] = [{"kind": "ServiceAccount", "name": "kubevirt-operator", "namespace": "kubevirt"}]
    with pytest.raises(ValueError, match="already bound"):
        kv.reject_existing_authority(fake([binding]))


def test_wrong_or_additional_tagged_node_fails():
    node = ready_node()
    other = ready_node()
    other["metadata"]["name"] = "unrelated"
    bind(other)
    with pytest.raises(ValueError, match="exclusive"):
        kv.pilot(fake([node, other]), unbound=True)
    bind(node)
    with pytest.raises(ValueError, match="exclusive"):
        kv.pilot(fake([node, other]))
    node["metadata"]["managedFields"][0]["manager"] = "foreign"
    with pytest.raises(ValueError, match="ownership"):
        kv.pilot(fake([node]))


@pytest.mark.parametrize("dry_run", [True, False])
def test_node_patch_only_sets_signed_label(monkeypatch, dry_run):
    node = ready_node()
    executor = initial.Executor()
    executor.initial_profile = kv.FOUNDATION
    item = kv.pilot_identity()
    identifier = initial.object_identity(item)
    item["metadata"]["annotations"] = {"delivery.re8ch.com/release-id": "example"}
    executor.create_only_expected = {identifier: item}
    executor.create_only_uids = {}
    calls = []

    def command(args, stdin=None, **kwargs):
        if args[1] == "get":
            return fake([node]).command(args)
        assert args[:3] == ["kubectl", "apply", "--server-side"]
        assert "--force-conflicts" not in args
        assert ("--dry-run=server" in args) == dry_run
        expected = kv.pilot_identity()
        expected["metadata"].update(uid="uid", resourceVersion="12")
        assert json.loads(stdin) == expected
        calls.append(expected)
        if not dry_run:
            bind(node)
        return SimpleNamespace(stdout=json.dumps(expected))

    monkeypatch.setattr(executor, "command", command)
    executor.kubevirt_pilot_uid = "replaced"
    with pytest.raises(ValueError, match="replaced"):
        executor.apply([item], MANAGER, dry_run)
    assert not calls
    executor.kubevirt_pilot_uid = "uid"
    executor.apply([item], MANAGER, dry_run)
    assert len(calls) == 1
    assert executor.create_only_uids == ({} if dry_run else {identifier: "uid"})


def test_receipts_bound_per_profile_on_same_revision(tmp_path):
    import publisher_receipt as receipt
    import platform_root_bootstrap as bootstrap

    revision = "c" * 40
    proofs = []
    for run_id, profile in enumerate(kv.PROFILES, 10):
        assert profile in bootstrap.PUBLICATION_PROFILES
        run = {"id": run_id, "head_sha": revision, "head_branch": "main",
               "head_repository": {"id": receipt.REPOSITORY_ID},
               "repository": {"id": receipt.REPOSITORY_ID, "full_name": receipt.REPOSITORY},
               "path": receipt.WORKFLOW, "display_title": "platform-root-bootstrap / " + profile,
               "event": "workflow_dispatch", "status": "completed", "conclusion": "success", "run_attempt": 1}
        artifact = kv.digest(kv.canonical(initial.contract(profile)))
        publication = receipt.publication(profile, artifact, revision, str(run_id), 1)
        (tmp_path / "publication.json").write_text(json.dumps(publication))
        proofs.append(receipt.completed_predicate(run, tmp_path))
        with pytest.raises(ValueError):
            receipt.completed_predicate({**run, "id": run_id + 1}, tmp_path)
    assert len({p["artifactDigest"] for p in proofs}) == len(kv.PROFILES)


def test_foundation_recovery_only_persists_original_complete_apply(tmp_path, monkeypatch):
    import operation_materialize

    profile = kv.FOUNDATION
    root = tmp_path / profile
    artifact = tmp_path / "artifact"
    initial.compile_profile(profile, artifact)
    operation = "68c00891-c0ef-4b3f-9ffc-252ff15cd814"
    plan = dict(profile=profile, inventory=[initial.object_identity(d) for d in initial.objects(profile)],
                kubevirtDependencies={"nodeUID": "uid"},
                planHash="sha256:2453ec0041c9dd82595b6300f7b7be27002f093bf425326efe02dd349a51c984")
    monkeypatch.setattr(operation_materialize.uuid, "uuid4", lambda: operation)
    monkeypatch.setattr(initial, "STATE_ROOT", tmp_path)
    monkeypatch.setattr(initial, "verified_source", lambda *_: None)
    monkeypatch.setattr(initial, "prepare", lambda *a, **kw: plan)
    node = ready_node()
    node.update(kind="Node", apiVersion="v1")
    live = {"Node": node}
    writes = []

    class Fake(initial.Executor):
        kubevirt_pilot_uid = "uid"

        def command(self, argv, stdin=None, timeout=60):
            if argv[1:3] == ["get", "nodes"]:
                return fake([node]).command(argv)
            if argv[1] == "get":
                result = live.get("ConfigMap" if argv[2] == "configmap" else argv[2])
                if result is None:
                    assert "--ignore-not-found" in argv
                    return SimpleNamespace(stdout="")
            elif argv[1:3] == ["patch", "configmap"]:
                result = live["ConfigMap"]
                patch = json.loads(Path(argv[-1]).read_text())
                for key in ("resourceVersion", "uid"):
                    assert patch["metadata"][key] == result["metadata"][key]
                assert set(patch["data"]) == {"accepted-state.json", "last-result.json"}
                result.update(data=patch["data"])
                writes.append("state")
            else:
                assert argv[1] in ("apply", "create")
                result = json.loads(stdin)
                kind = result["kind"]
                if "--dry-run=server" not in argv:
                    writes.append(kind)
                    if kind == "Node":
                        bind(node)
                    else:
                        result["metadata"].update(uid="uid-" + kind, resourceVersion="2")
                        result.pop("globalDefault", None)
                        live[kind] = result
            return SimpleNamespace(stdout=json.dumps(result), returncode=0)

    executor = Fake()
    args = (profile, "sha256:" + "a"*64, "a"*40, "1", initial.EXACT_APPROVALS[profile], kv.WINDOW, artifact)
    with monkeypatch.context() as patch:
        def interrupted(*args, **kwargs):
            raise RuntimeError("interrupted before checkpoint")
        patch.setattr(initial, "readback", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            initial.execute(*args, plan["planHash"], executor=executor)
    writes.clear()

    def finalize(key=None):
        return initial.finalization(*args, "b"*40, key, executor=executor)

    live["PriorityClass"]["globalDefault"] = True
    with pytest.raises(ValueError, match="non-default"):
        finalize()
    del live["PriorityClass"]["globalDefault"]
    recovery = finalize()
    with pytest.raises(ValueError, match="plan hash"):
        finalize("wrong")
    assert not writes
    finalize(recovery["planHash"])
    assert writes == ["state"]
    receipt = json.loads((root / "receipt.json").read_text())
    assert receipt["outcome"] == "applied" and not receipt["runtimeHealthVerified"]
    assert len(receipt["objects"]) == 5 and not (root / "in-flight.json").exists()
    finalize(finalize()["planHash"])
    assert writes == ["state"]


def test_placement_only_takes_the_original_required_affinity(monkeypatch):
    deployment = kv.objects(kv.OPERATOR)[-1]
    old = kv.affinity(deployment)[kv.REQUIRED]
    manager = "re8ch-release/platform-root-" + kv.PLACEMENT
    fields = {"f:" + kv.REQUIRED: {}}
    for part in ("nodeAffinity", "affinity", "spec", "template", "spec"):
        fields = {"f:" + part: fields}
    owner = {"manager": "re8ch-release/platform-root-" + kv.OPERATOR, "operation": "Update", "fieldsV1": fields}
    deployment["metadata"].update(uid="existing", resourceVersion="17", managedFields=[owner])
    monkeypatch.setattr(kv, "SOURCE", kv.digest(kv.canonical(deployment["spec"])))
    patch, = kv.objects(kv.PLACEMENT)
    desired = {"nodeSelectorTerms": [{"matchExpressions": [
        {"key": kv.PILOT, "operator": "In", "values": ["enabled"]}]}]}
    assert patch["spec"] == {"template": {"spec": {"affinity": {"nodeAffinity": {kv.REQUIRED: desired}}}}}
    kv.affinity(deployment)[kv.REQUIRED] = desired
    monkeypatch.setattr(kv, "DESTINATION", kv.digest(kv.canonical(deployment["spec"])))
    kv.affinity(deployment)[kv.REQUIRED] = old
    calls = []

    def command(argv, stdin=None, **kwargs):
        if argv[1] == "get":
            assert "--show-managed-fields" in argv
        else:
            assert argv[:3] == ["kubectl", "apply", "--server-side"]
            assert "--force-conflicts" in argv
            expected, = kv.objects(kv.PLACEMENT)
            expected["metadata"].update(uid="existing", resourceVersion="17")
            assert json.loads(stdin) == expected
            calls.append(argv)
            if "--dry-run=server" not in argv:
                kv.affinity(deployment)[kv.REQUIRED] = desired
                owner.update(manager=manager, operation="Apply")
        return SimpleNamespace(stdout=json.dumps(deployment))

    executor = initial.Executor()
    executor.initial_profile = kv.PLACEMENT
    executor.command = command
    executor.create_only_uids = {}
    patch["metadata"]["annotations"] = {"delivery.re8ch.com/release-id": "unused"}
    executor.create_only_expected = {kv.DEPLOYMENT: patch}
    executor.placement_uid = "replacement"

    def apply(dry_run=True):
        executor.apply([patch], manager, dry_run, {kv.DEPLOYMENT})

    with pytest.raises(ValueError, match="identity"):
        apply()
    executor.placement_uid = "existing"
    original = owner["manager"]
    owner["manager"] = "external"
    with pytest.raises(ValueError, match="ownership"):
        apply()
    owner["manager"] = original
    deployment["spec"]["replicas"] = 2
    with pytest.raises(ValueError, match="spec"):
        apply()
    deployment["spec"]["replicas"] = 1
    assert not calls
    apply()
    assert not executor.create_only_uids
    apply(False)
    assert executor.create_only_uids == {kv.DEPLOYMENT: "existing"}
    with pytest.raises(ValueError, match="already in use"):
        apply()
    assert len(calls) == 2
