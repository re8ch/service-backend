from pathlib import Path
import importlib.util
import io
import json
import urllib.error


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "biziops_ga4",
    ROOT / "operations/biziops/adapters/ga4.py",
)
ga4 = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(ga4)


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


def test_run_report_preserves_query_and_provider_response(monkeypatch):
    query = {
        "dateRanges": [{"startDate": "30daysAgo", "endDate": "yesterday"}],
        "dimensions": [{"name": "sessionSource"}, {"name": "landingPage"}],
        "metrics": [{"name": "sessions"}, {"name": "engagedSessions"}],
    }
    provider_response = {
        "dimensionHeaders": [{"name": "sessionSource"}, {"name": "landingPage"}],
        "metricHeaders": [
            {"name": "sessions", "type": "TYPE_INTEGER"},
            {"name": "engagedSessions", "type": "TYPE_INTEGER"},
        ],
        "rows": [{
            "dimensionValues": [{"value": "google"}, {"value": "/en/"}],
            "metricValues": [{"value": "7"}, {"value": "5"}],
        }],
        "rowCount": 1,
    }
    seen = {}

    def fake_urlopen(request, timeout):
        seen["url"] = request.full_url
        seen["authorization"] = request.headers["Authorization"]
        seen["query"] = json.loads(request.data)
        seen["timeout"] = timeout
        return Response(json.dumps(provider_response).encode())

    monkeypatch.setattr(ga4.urllib.request, "urlopen", fake_urlopen)
    result = ga4.observe_reports(
        "123456789",
        "secret-access-token",
        [{"name": "acquisition", "query": query}],
        10,
    )

    assert seen == {
        "url": "https://analyticsdata.googleapis.com/v1beta/properties/123456789:runReport",
        "authorization": "Bearer secret-access-token",
        "query": query,
        "timeout": 10,
    }
    assert result["property"] == "properties/123456789"
    assert result["reports"][0] == {
        "name": "acquisition",
        "state": "observed",
        "query": query,
        "result": provider_response,
    }
    assert "secret-access-token" not in json.dumps(result)


def test_http_error_is_explicit_and_does_not_invent_a_result(monkeypatch):
    def fail(*_args, **_kwargs):
        raise urllib.error.HTTPError("https://example.invalid", 403, "forbidden", {}, None)

    monkeypatch.setattr(ga4.urllib.request, "urlopen", fail)
    query = {"metrics": [{"name": "sessions"}]}
    result = ga4.observe_reports(
        "properties/42",
        "secret",
        [{"name": "traffic", "query": query}],
        1,
    )

    report = result["reports"][0]
    assert report == {
        "name": "traffic",
        "state": "error",
        "query": query,
        "error": "HTTPError",
        "status": 403,
    }
    assert "result" not in report


def test_missing_configuration_is_unknown_not_zero():
    result = ga4.unconfigured("123")
    assert result == {
        "state": "unconfigured",
        "provider": "google-analytics-4",
        "reason": "missing-read-credentials-or-property",
        "property": "properties/123",
    }
    assert "reports" not in result


def test_invalid_report_definition_is_isolated():
    result = ga4.observe_reports(
        "123",
        "secret",
        [{"name": "missing-query"}, {"query": {"metrics": []}}],
        1,
    )
    assert result["reports"] == [
        {"name": "missing-query", "state": "error", "error": "InvalidReportDefinition"},
        {"name": "unknown", "state": "error", "error": "InvalidReportDefinition"},
    ]
