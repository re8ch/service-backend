import json
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "operations/releases"))
import platform_root_initial as initial
from merchant import pilot_release as p


def test_approved_pair_and_retirement():
    receiver, online = p.network.render(p.policy(p.SEED), enable=True)
    assert online == p.policy(p.ONLINE)
    assert p.policy(p.OFFLINE) == p.network.rollback(online)
    guard = p.policy(p.INGRESS)["spec"]
    assert guard["ingress"] == receiver["spec"]["ingress"]
    grant, = guard["ingress"]
    labels = grant["fromEndpoints"][0]["matchLabels"]
    assert len(guard["ingressDeny"]) == 3
    for (key, value), denial in zip(labels.items(), guard["ingressDeny"]):
        assert denial["toPorts"] == grant["toPorts"]
        expressions = denial["fromEndpoints"][0]["matchExpressions"]
        assert expressions[0] == {"key": key, "operator": "NotIn", "values": [value]}
        assert any(e["key"] == p.network.NS for e in expressions)
    retired = p.policy(p.RETIRE)["spec"]
    assert "ingress" not in retired
    assert retired["ingressDeny"] == [{"fromEntities": ["all"], "toPorts": grant["toPorts"]}]


@pytest.mark.parametrize("phase", p.PROFILES)
def test_release_boundary(phase):
    assert initial.EXACT_APPROVALS[phase] == f"issue://re8ch/service-backend/{6101 if phase == p.INGRESS else 6107}"
    assert (phase in initial.CREATE_ONLY_PROFILES) == (phase == p.INGRESS)
    with pytest.raises(ValueError, match="window"):
        p.preflight(None, phase, "audit://another")
    auth = initial.contract(phase)["spec"]["authorization"]
    assert len(auth["objectNames"]) == 2 and not auth["allowClusterScoped"]
    assert auth["forceConflictObjects"] == []
    if phase != p.INGRESS:
        assert auth["fieldManager"] == p.manager(phase)
    live = p.policy(phase)
    live["metadata"]["uid"] = "uid"
    with pytest.raises(ValueError, match="not valid"):
        p.exact(live, p.policy(phase))
    live["status"] = {"conditions": [{"type": "Valid", "status": "True"}]}
    p.exact(live, p.policy(phase))
    live["specs" if "spec" in live else "spec"] = {}
    with pytest.raises(ValueError, match="exact"):
        p.exact(live, p.policy(phase))


@pytest.mark.parametrize("phase", p.EXISTING)
def test_migration_stops_before_stale_fields(monkeypatch, phase):
    current = {"uid": "u", "resourceVersion": "r"}
    monkeypatch.setattr(p, "preflight", lambda *args: current)
    source = p.policy({p.ONLINE: p.SEED, p.OFFLINE: p.ONLINE, p.RETIRE: p.INGRESS}[phase])
    old = "specs" if phase == p.OFFLINE else "spec"
    new = "specs" if phase == p.ONLINE else "spec"
    calls = []
    def server(args):
        calls.append(args)
        assert args[:4] == ["kubectl", "patch", "ciliumnetworkpolicy", source["metadata"]["name"]]
        assert "--type=json" in args and "--force-conflicts" not in args
        patch = json.loads(args[args.index("-p") + 1])
        assert patch[:3] == [
            {"op": "test", "path": "/metadata/uid", "value": "u"},
            {"op": "test", "path": "/metadata/resourceVersion", "value": "r"},
            {"op": "test", "path": "/" + old, "value": source[old]}]
        assert patch[3:-1] == ([] if phase == p.RETIRE else [{"op": "remove", "path": "/" + old}])
        result = p.policy(phase)
        assert patch[-1] == {"op": "replace" if phase == p.RETIRE else "add",
                             "path": "/" + new, "value": result[new]}
        result["metadata"].update(current)
        return SimpleNamespace(stdout=json.dumps(result))
    executor = initial.Executor()
    executor.initial_profile = phase
    executor.pilot_window, executor.pilot_source, executor.pilot_policy_uid = "", current, "u"
    executor.command = server
    def request(dry=True, force=None):
        doc = p.policy(phase)
        executor.apply([doc], p.manager(phase), dry_run=dry, force_objects=force)
        return doc
    assert "uid" not in request()["metadata"]
    assert "--dry-run=server" in calls[0]
    assert request(False)["metadata"]["uid"] == "u"
    assert len(calls) == 2 and "--dry-run=server" not in calls[1]
    with pytest.raises(ValueError, match="scope"):
        request(force={p.EXISTING[phase][0]})
    executor.pilot_policy_uid = "changed"
    with pytest.raises(ValueError, match="changed"):
        request()
    executor.pilot_policy_uid = "u"
    stale = p.policy(phase)
    stale["metadata"].update(current)
    stale[old] = source[old]
    executor.command = lambda args: SimpleNamespace(stdout=json.dumps(stale))
    with pytest.raises(ValueError, match="exact"):
        request()


def test_rollback_requires_both_original_and_latest_receipts(monkeypatch):
    obj = p.policy(p.ONLINE)
    release = "platform-root-" + p.SEED
    obj["metadata"].update(uid=p.POLICY_UID, resourceVersion="r",
        annotations={"delivery.re8ch.com/release-id": release, "delivery.re8ch.com/artifact-digest": "seed"},
        managedFields=[{"manager": "re8ch-release/" + release}])
    def get(executor, ns, kind, name, **kwargs):
        if kind != "configmap":
            return obj
        phase = name.removeprefix("ssa-state-platform-root-")
        digest = "seed" if phase == p.SEED else "current"
        state = {"releaseId": "platform-root-" + phase, "clusterRef": "re8ch", "acceptedDigest": digest,
                 "appliedDigest": digest, "objectRefs": [{"apiVersion": obj["apiVersion"], "kind": obj["kind"],
                 "namespace": ns, "name": obj["metadata"]["name"], "uid": uids[phase]}]}
        return {"data": {"accepted-state.json": json.dumps(state)}}
    monkeypatch.setattr(p, "get", get)
    uids = {p.SEED: p.POLICY_UID, p.ONLINE: p.POLICY_UID}
    assert p.accepted(None, p.ONLINE, valid=False)["uid"] == p.POLICY_UID
    for phase in uids:
        uids[phase] = "drift"
        with pytest.raises(ValueError, match="receipt"):
            p.accepted(None, p.ONLINE, valid=False)
        uids[phase] = p.POLICY_UID


def test_rollback_can_restore_an_invalid_but_unchanged_source(monkeypatch):
    seen = []
    monkeypatch.setattr(p, "halted", lambda executor: seen.append("halted"))
    monkeypatch.setattr(p, "accepted", lambda executor, phase, valid=True: seen.append((phase, valid)))
    for phase in (p.OFFLINE, p.RETIRE):
        p.preflight(None, phase, f"audit://re8ch/service-backend/6107/{phase}-window")
    assert seen == ["halted", (p.ONLINE, False), "halted", (p.OFFLINE, True), (p.INGRESS, False)]


def test_halt_requires_detached_stopped_guest_without_vmi(monkeypatch):
    devices = {"autoattachPodInterface": False}
    vm = {"metadata": {"uid": p.VM_UID}, "spec": {"runStrategy": "Halted",
          "template": {"spec": {"domain": {"devices": devices}}}}, "status": {"printableStatus": "Stopped"}}
    monkeypatch.setattr(p, "get", lambda *args: vm)
    def guest(running=False):
        p.halted(SimpleNamespace(command=lambda args: SimpleNamespace(stdout="vmi" if running else "")))
    guest()
    with pytest.raises(ValueError, match="detach"):
        guest(True)
    devices["interfaces"] = [{"name": "default"}]
    with pytest.raises(ValueError, match="detach"):
        guest()
