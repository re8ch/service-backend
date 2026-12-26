from pathlib import Path
import importlib.util


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("biziops_report", ROOT / "operations/biziops/report.py")
module = importlib.util.module_from_spec(SPEC)
assert SPEC.loader
SPEC.loader.exec_module(module)


def test_report_preserves_provider_sections_without_publishing_native_rows():
    report = module.render({
        "observedAt": "2026-12-01T00:00:00Z",
        "providerObservations": {
            "cloudflare": {"state": "observed", "data": {"secret-row": {"requests": 12}}},
            "google-analytics-4": {"state": "observed", "reports": [{
                "name": "acquisition", "state": "observed", "query": {"metrics": [{"name": "activeUsers"}]},
                "result": {"rowCount": 1, "rows": [{"metricValues": [{"value": "4"}]}]},
            }]},
            "posthog": {"state": "observed", "projects": [{
                "id": 1, "name": "RE8CH", "state": "observed", "queryPath": "/query/",
                "query": {"kind": "HogQLQuery"}, "evidence": {"columns": ["sessions_30d"], "results": [[3]]},
            }]},
        },
    })
    assert "## cloudflare" in report
    assert "## google-analytics-4" in report
    assert "## posthog" in report
    assert '"nativeRows":1' in report
    assert '"value":"4"' not in report
    assert '[[3]]' not in report
    assert '"requests":12' not in report
    assert "retained only in the access-controlled workflow artifact" in report
    assert "Native metric names and query results are not reconciled" in report


def test_report_labels_cross_source_statements_as_inferences():
    report = module.render({
        "providerObservations": {},
        "correlations": [{
            "label": "inference",
            "statement": "A release may coincide with lower engagement",
            "sources": ["ga4", "posthog"],
        }],
    })
    assert "**INFERENCE:**" in report
    assert "`ga4`, `posthog`" in report
    assert "not provider facts" in report


def test_empty_report_does_not_invent_zero():
    report = module.render({"providerObservations": {}})
    assert "absence is not reported as zero" in report
    assert "unknown" in report
