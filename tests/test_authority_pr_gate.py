import importlib.util
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def load_gate():
    path = ROOT / "operations/releases/authority_pr_gate.py"
    spec = importlib.util.spec_from_file_location("authority_pr_gate", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def payload(*checks, state="OPEN"):
    return {"state": state, "statusCheckRollup": list(checks)}


def test_gate_requires_at_least_one_completed_check():
    gate = load_gate()
    assert gate.evaluate(payload()).state == "waiting"
    assert gate.evaluate(payload({"name": "render", "status": "IN_PROGRESS", "conclusion": ""})).state == "waiting"


def test_gate_accepts_only_completed_non_failing_conclusions():
    gate = load_gate()
    result = gate.evaluate(
        payload(
            {"name": "render", "status": "COMPLETED", "conclusion": "SUCCESS"},
            {"name": "CodeQL", "status": "COMPLETED", "conclusion": "NEUTRAL"},
            {"name": "optional", "status": "COMPLETED", "conclusion": "SKIPPED"},
        )
    )
    assert result.state == "ready"


def test_gate_fails_closed_on_bad_or_missing_conclusions():
    gate = load_gate()
    for conclusion in ("FAILURE", "CANCELLED", "TIMED_OUT", "ACTION_REQUIRED", "STALE", ""):
        result = gate.evaluate(payload({"name": "render", "status": "COMPLETED", "conclusion": conclusion}))
        assert result.state == "failed"
        assert result.details == (f"render:{conclusion or 'UNKNOWN'}",)


def test_gate_fails_if_pr_is_no_longer_open():
    gate = load_gate()
    result = gate.evaluate(payload(state="MERGED"))
    assert result.state == "failed"
