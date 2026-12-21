import importlib.util
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).parents[1]
SPEC = importlib.util.spec_from_file_location(
    "public_evidence_validate", ROOT / "operations/public-evidence/validate.py"
)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def envelope():
    return {
        "version": 1,
        "claimType": "health",
        "subjectHandle": "hmac-sha256:" + "a" * 64,
        "sourceRevision": "b" * 40,
        "policyDigest": "sha256:" + "c" * 64,
        "timeBucket": "2026-11-01",
        "publishAfter": "2026-11-02",
        "result": "healthy",
        "cohortBand": "10-49",
        "metricBand": "high",
        "commitmentRoot": "sha256:" + "d" * 64,
        "evidenceClass": "public-aggregate",
    }


def test_valid_public_envelope_is_accepted():
    MODULE.validate_document(envelope())


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("tenant", "example"),
        ("detail", "person@example.com"),
        ("detail", "10.0.0.1"),
        ("detail", "123e4567-e89b-12d3-a456-426614174000"),
        ("detail", "2026-11-01T12:34:56Z"),
    ],
)
def test_private_witness_fields_and_values_are_rejected(key, value):
    candidate = envelope()
    candidate[key] = value
    with pytest.raises(MODULE.EvidenceError):
        MODULE.validate_document(candidate)


def test_low_entropy_subject_and_short_delay_are_rejected():
    candidate = envelope()
    candidate["subjectHandle"] = "sha256:" + "a" * 64
    with pytest.raises(MODULE.EvidenceError, match="schema-invalid"):
        MODULE.validate_document(candidate)
    candidate = envelope()
    candidate["publishAfter"] = candidate["timeBucket"]
    with pytest.raises(MODULE.EvidenceError, match="publication-delay-too-short"):
        MODULE.validate_document(candidate)


def test_suppressed_cohort_cannot_publish_a_metric_band():
    candidate = envelope()
    candidate["cohortBand"] = "suppressed"
    with pytest.raises(MODULE.EvidenceError, match="suppressed-cohort-leaks-metric"):
        MODULE.validate_document(candidate)


def test_policy_covers_every_public_surface_and_private_witness_class():
    policy = yaml.safe_load(
        (ROOT / "contracts/public-evidence-privacy/policy.yaml").read_text()
    )["spec"]
    assert {"repository", "issue", "discussion", "wiki", "pages", "actions-summary", "actions-artifact"} <= set(
        policy["publicSurfaces"]
    )
    assert policy["aggregation"]["minimumCohortSize"] == 5
    assert policy["commitment"]["minimumNonceBytes"] >= 32
    assert policy["privateWitness"]["rawEvidenceStore"] == "approved-restricted-system"


def live_view():
    return {
        "version": 1,
        "evidenceClass": "live-anonymized",
        "origin": "https://srn.observer",
        "scope": "provider-cluster",
        "handleEpoch": "2026-12",
        "view": "triage",
        "generatedAt": "2026-12-21T13:00:00Z",
        "window": {"start": 1797850000, "end": 1797857200, "stepSeconds": 60},
        "series": [
            {"metric": "node_ready", "labels": {"kind": "node", "subject": "h:" + "a" * 16}, "values": [[1797857200, 1]]},
            {"metric": "alerts_firing", "labels": {"kind": "alert", "alertname": "Re8chScrapeTargetDown", "severity": "warning"}, "value": 22},
        ],
    }


def test_live_view_is_accepted():
    MODULE.validate_live_view(live_view())


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda v: v["series"][0]["labels"].update(node="r640"), "label-not-allowed"),
        (lambda v: v["series"][0]["labels"].update(subject="h:" + "a" * 8), "schema-invalid"),
        (lambda v: v["series"][0]["labels"].update(alertname="10.68.8.53:9100"), "forbidden-value:ipv4"),
        (lambda v: v.update(origin="https://example.com"), "origin-not-allowed"),
        (lambda v: v.update(scope="customer"), "schema-invalid"),
        (lambda v: v["series"].append({"metric": "x", "labels": {}, "namespace": "kube-system"}), "schema-invalid"),
    ],
)
def test_live_view_rejects_names_addresses_and_other_scopes(mutate, reason):
    candidate = live_view()
    mutate(candidate)
    with pytest.raises(MODULE.EvidenceError, match=reason):
        MODULE.validate_live_view(candidate)


def test_live_class_keeps_handles_keyed_and_rotating():
    policy = yaml.safe_load(
        (ROOT / "contracts/public-evidence-privacy/policy.yaml").read_text()
    )["spec"]
    live = policy["liveAnonymized"]
    assert live["subjectHandle"]["algorithm"] == "hmac-sha256"
    assert live["subjectHandle"]["maximumEpochDays"] <= 31
    assert live["subjectHandle"]["minimumHandleBits"] >= 64
    assert live["scope"] == "provider-cluster"
    assert {"customer-telemetry", "logs", "traces", "handle-key"} <= set(live["forbiddenPayloadClasses"])
    # The delayed envelope for every other public surface is unchanged.
    assert policy["aggregation"]["minimumPublicationDelayHours"] == 24
