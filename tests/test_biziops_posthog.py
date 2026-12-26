from pathlib import Path
import importlib.util
import io
import json
import urllib.error


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "biziops_posthog", ROOT / "operations/biziops/adapters/posthog.py"
)
module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(module)


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


def test_collect_retains_native_query_and_response(monkeypatch):
    responses = {
        "/api/projects/?limit=100": {"results": [{"id": 347656, "name": "RE8CH"}], "next": None},
        "/api/projects/347656/query/": {
            "columns": ["sessions_30d", "events_all_time"],
            "results": [[3, 12]],
            "timings": [{"k": "query", "t": 0.2}],
        },
    }

    def fake_urlopen(request, timeout):
        del timeout
        path = request.full_url.removeprefix("https://eu.posthog.com")
        return Response(json.dumps(responses[path]).encode())

    monkeypatch.setattr(module.urllib.request, "urlopen", fake_urlopen)
    result = module.collect("https://eu.posthog.com", "secret", 5)
    project = result["projects"][0]
    assert result["provider"] == "posthog"
    assert project["query"]["kind"] == "HogQLQuery"
    assert "properties.$host = 're8ch.com'" in project["query"]["query"]
    assert project["evidence"] == responses["/api/projects/347656/query/"]
    assert "sessions30d" not in project


def test_projects_follows_pagination(monkeypatch):
    pages = {
        "/api/projects/?limit=100": {
            "results": [{"id": 1, "name": "One"}],
            "next": "https://eu.posthog.com/api/projects/?limit=100&offset=100",
        },
        "/api/projects/?limit=100&offset=100": {
            "results": [{"id": 2, "name": "Two"}],
            "next": None,
        },
    }

    def fake_request(_host, _token, path, _timeout, _payload=None):
        key = path.removeprefix("https://eu.posthog.com")
        return pages[key]

    monkeypatch.setattr(module, "request", fake_request)
    assert [item["id"] for item in module.projects("https://eu.posthog.com", "secret", 5)] == [1, 2]


def test_projects_rejects_cross_authority_pagination(monkeypatch):
    monkeypatch.setattr(
        module,
        "request",
        lambda *_args: {"results": [], "next": "https://attacker.invalid/steal"},
    )
    try:
        module.projects("https://eu.posthog.com", "secret", 5)
    except ValueError as error:
        assert "escaped" in str(error)
    else:
        raise AssertionError("expected cross-authority pagination to fail")


def test_project_query_failure_is_explicit_unknown_not_zero(monkeypatch):
    monkeypatch.setattr(module, "projects", lambda *_args: [{"id": 1, "name": "RE8CH"}])

    def fail(*_args):
        raise urllib.error.HTTPError("https://example.invalid", 403, "forbidden", {}, None)

    monkeypatch.setattr(module, "request", fail)
    project = module.collect("https://eu.posthog.com", "secret", 5)["projects"][0]
    assert project["state"] == "error"
    assert project["error"] == "HTTPError"
    assert project["httpStatus"] == 403
    assert project["httpReason"] == "forbidden"
    assert "evidence" not in project
    assert module.collect("https://eu.posthog.com", "secret", 5)["state"] == "error"


def test_empty_project_discovery_is_explicit(monkeypatch):
    monkeypatch.setattr(module, "projects", lambda *_args: [])
    assert module.collect("https://eu.posthog.com", "secret", 5)["state"] == "empty"
