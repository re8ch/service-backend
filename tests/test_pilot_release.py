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
    assert initial.EXACT_APPROVALS[phase] == "issue://re8ch/service-backend/6101"
    assert (phase in initial.CREATE_ONLY_PROFILES) == (phase == p.INGRESS)
    with pytest.raises(ValueError, match="window"):
        p.preflight(None, phase, "audit://another")
    auth = initial.contract(phase)["spec"]["authorization"]
    assert len(auth["objectNames"]) == 2 and not auth["allowClusterScoped"]
    assert auth["forceConflictObjects"] == ([] if phase == p.INGRESS else [p.EXISTING[phase][0]])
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
    def server(args, raw):
        assert "--dry-run=server" in args
        item = json.loads(raw)
        assert item["metadata"]["resourceVersion"] == "r"
        result = p.policy(phase)
        result["metadata"].update(current)
        return SimpleNamespace(stdout=json.dumps(result))
    executor = SimpleNamespace(pilot_window="", pilot_source=current, pilot_policy_uid="u", command=server)
    def request():
        p.guard_patch(executor, phase, p.policy(phase), p.manager(phase), {p.EXISTING[phase][0]})
    request()
    executor.pilot_policy_uid = "changed"
    with pytest.raises(ValueError, match="changed"):
        request()
    executor.pilot_policy_uid = "u"
    executor.command = lambda args, raw: SimpleNamespace(stdout=json.dumps(
        {**json.loads(raw), "spec": {"stale": True}}))
    with pytest.raises(ValueError, match="exact"):
        request()


def test_rollback_can_restore_an_invalid_but_unchanged_source(monkeypatch):
    seen = []
    monkeypatch.setattr(p, "halted", lambda executor: seen.append("halted"))
    monkeypatch.setattr(p, "accepted", lambda executor, phase, valid=True: seen.append((phase, valid)))
    for phase in (p.OFFLINE, p.RETIRE):
        p.preflight(None, phase, f"audit://re8ch/service-backend/6101/{phase}-window")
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
