"""Tests for GitHub App-owned Agent Town Issue materialization."""

import importlib.util
import hashlib
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "operations/agent-orchestra/github_issue_materialize.py"
SPEC = importlib.util.spec_from_file_location("github_issue_materialize", PATH)
module = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(module)


def test_materialize_creates_signed_issue(monkeypatch):
    calls = []

    def fake_request(path, token, method="GET", body=None):
        calls.append((path, token, method, body))
        if method == "GET":
            return {"items": []}
        return {"number": 42, "html_url": "https://github.com/re8ch/service-backend/issues/42"}

    monkeypatch.setattr(module, "request", fake_request)
    result = module.materialize("re8ch/service-backend", "planner:42", "centurion-quasar",
                                "Plan native fan-out", "Use GitHub primitives.", "https://github.com/re8ch/service-backend/issues/4016", "token")
    assert result["created"] is True
    create = calls[-1]
    assert create[2] == "POST"
    assert create[3]["title"] == "[centurion-quasar] Plan native fan-out"
    assert "agent-town-task-ref:planner:42" in create[3]["body"]
    assert "re8ch-enterprise-collaboration[bot]" in create[3]["body"]


def test_materialize_reuses_exact_task_marker(monkeypatch):
    issue = {"number": 7, "html_url": "https://github.com/re8ch/service-backend/issues/7",
             "body": "<!-- agent-town-task-ref:planner:42 -->"}
    calls = []

    def fake_request(path, *args, **kwargs):
        calls.append(path)
        return {"items": [issue]}

    monkeypatch.setattr(module, "request", fake_request)
    result = module.materialize("re8ch/service-backend", "planner:42", "centurion-quasar",
                                "Plan", "Body", "", "token")
    assert result == {"created": False, "number": 7, "url": issue["html_url"]}
    assert calls[0].startswith("/search/issues?")
    assert "per_page=1" in calls[0]


def test_materialize_rejects_untrusted_identity():
    try:
        module.materialize("re8ch/service-backend", "planner:42", "../admin", "Plan", "Body", "", "token")
    except ValueError as exc:
        assert str(exc) == "invalid agent reference"
    else:
        raise AssertionError("invalid agent ref was accepted")


def test_workflow_mints_collaboration_app_token_without_github_token():
    workflow_path = ROOT / ".github/workflows/agent-town-issue-materialize.yml"
    raw = workflow_path.read_text()
    workflow = yaml.safe_load(raw)
    job = workflow["jobs"]["materialize"]
    steps = job["steps"]
    token = next(step for step in steps if step.get("id") == "app-token")
    checkout = next(step for step in steps if step.get("name") == "Check out trusted materializer")
    assert job["container"]["image"].startswith("python:3.13-bookworm@sha256:")
    assert checkout["with"]["filter"] == "blob:none"
    assert checkout["with"]["sparse-checkout"] == "operations/agent-orchestra/github_issue_materialize.py"
    assert checkout["with"]["sparse-checkout-cone-mode"] is False
    assert "RE8CH_ENTERPRISE_COLLABORATION_APP_ID" in raw
    assert "RE8CH_ENTERPRISE_COLLABORATION_APP_PRIVATE_KEY" in raw
    assert token["with"]["permission-issues"] == "write"
    assert "secrets.GITHUB_TOKEN" not in raw


def test_enterprise_app_avatar_assets_match_contract():
    suite_path = ROOT / "operations/migrations/github-first-control-plane/github-app-registrations/re8ch-enterprise-app-suite.yaml"
    suite = yaml.safe_load(suite_path.read_text())
    apps = {app["name"]: app for app in suite["spec"]["apps"]}
    for name in ("re8ch-enterprise-collaboration", "re8ch-enterprise-delivery"):
        branding = apps[name]["branding"]
        asset = suite_path.parent / branding["avatarAsset"]
        assert asset.is_file()
        assert hashlib.sha256(asset.read_bytes()).hexdigest() == branding["avatarSha256"]
        assert branding["botSignature"] == f"{name}[bot]"
