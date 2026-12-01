import datetime as dt
import importlib.util
import io
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / "operations/biziops/adapters/cloudflare.py"
SPEC = importlib.util.spec_from_file_location("biziops_cloudflare", PATH)
module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(module)


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


def test_unconfigured_state_names_missing_inputs_without_faking_zero():
    result = module.observe_zone(None, None)

    assert result == {
        "provider": "cloudflare",
        "state": "unconfigured",
        "missing": ["CLOUDFLARE_API_TOKEN", "CLOUDFLARE_ZONE_ID"],
    }


def test_observation_preserves_native_graphql_data_and_query(monkeypatch):
    native_data = {
        "viewer": {
            "zones": [{
                "httpRequests1dGroups": [{
                    "dimensions": {"date": "2026-11-30"},
                    "sum": {"requests": 17, "pageViews": 4, "cachedRequests": 12},
                    "uniq": {"uniques": 3},
                }]
            }]
        }
    }
    captured = {}

    def fake_urlopen(request, timeout):
        captured["request"] = request
        captured["timeout"] = timeout
        return Response(json.dumps({"data": native_data}).encode())

    monkeypatch.setattr(module.urllib.request, "urlopen", fake_urlopen)
    result = module.observe_zone(
        "read-token",
        "zone-id",
        today=dt.date(2026, 12, 1),
        timeout=7,
    )

    assert result["state"] == "observed"
    assert result["data"] == native_data
    assert result["query"]["variables"] == {
        "zoneTag": "zone-id",
        "since": "2026-11-02",
        "until": "2026-12-01",
    }
    assert result["query"]["operationName"] == "Re8chZoneHttpRequests"
    assert "clientRequestHTTPHost" not in result["query"]["document"]
    assert "httpRequests1dGroups" in result["query"]["document"]
    assert captured["timeout"] == 7
    assert captured["request"].headers["Authorization"] == "Bearer read-token"
    sent = json.loads(captured["request"].data)
    assert sent["variables"] == result["query"]["variables"]
    assert "read-token" not in json.dumps(result)


def test_graphql_errors_remain_cloudflare_evidence(monkeypatch):
    errors = [{"message": "zone access denied", "extensions": {"code": "authz"}}]
    monkeypatch.setattr(
        module.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: Response(json.dumps({"data": None, "errors": errors}).encode()),
    )

    result = module.observe_zone(
        "read-token",
        "zone-id",
        since="2026-11-01",
        until="2026-11-30",
    )

    assert result["state"] == "error"
    assert result["errors"] == errors
    assert result["data"] is None
    assert result["query"]["variables"]["since"] == "2026-11-01"


def test_transport_failure_is_explicit_error(monkeypatch):
    monkeypatch.setattr(
        module,
        "graphql_request",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(TimeoutError()),
    )

    result = module.observe_zone("read-token", "zone-id", today=dt.date(2026, 12, 1))

    assert result["state"] == "error"
    assert result["error"] == "TimeoutError"
    assert "data" not in result


def test_rejects_partial_explicit_period():
    try:
        module.observe_zone("read-token", "zone-id", since="2026-11-01")
    except ValueError as error:
        assert str(error) == "since and until must be supplied together"
    else:
        raise AssertionError("expected incomplete period to fail")
