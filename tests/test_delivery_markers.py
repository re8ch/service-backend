import json

import pytest

from operations.delivery.markers import record
from operations.releases.unified_bundle import canonical, digest


@pytest.fixture
def pilot(tmp_path):
    env = dict(SENTRY_AUTH_TOKEN="sentry-token", SENTRY_PROJECT="service", SENTRY_ORG="demo",
               POSTHOG_HOST="https://eu.posthog.com", POSTHOG_PERSONAL_API_KEY="hog-token",
               POSTHOG_PROJECT_ID="42")
    release = "identity-preferences@" + "b"*40
    when = "2026-12-22T01:02:03+00:00"
    report = dict(apiVersion="delivery.re8ch.com/postcheck/v1alpha1", functional="verified",
                  domain="identity-access", scenario="identity.preferences", deploymentSource="preferences-sql",
                  sentryDeployRecorded=False, posthogAnnotationRecorded=False,
                  receiptId="sha256:" + "c"*64, release=release, deploymentAccepted=True,
                  environment="stage", deployedAt=when, clusterBindingDigest="a"*64, run="private-run",
                  deploymentKey=digest(canonical(["a"*64, release, "stage", when])))
    rows = {"sentry-token": [], "hog-token": []}

    def fake(url, token, payload=None):
        sentry = token == "sentry-token"
        assert url.startswith("https://sentry.io/api/0/organizations/demo/releases/" if sentry
                              else "https://eu.posthog.com/api/projects/42/annotations/")
        if payload:
            assert all(v not in json.dumps(payload) for v in (
                report["receiptId"], report["deploymentKey"], "a"*64, report["run"], token))
            if sentry:
                assert payload["projects"] == ["service"]
            rows[token].append(dict(payload, deleted=False))
            return payload, False
        return (rows[token] if sentry else dict(results=rows[token], next=None)), False

    def publish(request=fake, component="identity-preferences"):
        return record(report, component=component, environment="stage", journal=tmp_path/"markers.db",
                      env=env, request=request)
    return publish, report, rows, fake, env


def test_repeated_sql_acceptance_and_lag(pilot):
    publish, report, rows, _, _ = pilot
    assert all(publish().values())
    report.update(receiptId="sha256:"+"e"*64, run="retry")
    assert all(publish().values())
    assert [len(v) for v in rows.values()] == [1, 1]
    rows["hog-token"].clear()
    assert publish() == dict(sentryDeployRecorded=True, posthogAnnotationRecorded=False)
    assert not rows["hog-token"]


def test_ambiguous_write_is_never_replayed(pilot):
    publish, _, rows, fake, _ = pilot
    writes = []

    def request(url, token, payload=None):
        if token == "sentry-token" and payload:
            writes.append(token)
            raise TimeoutError("private")
        return fake(url, token, payload)
    for _ in range(2):
        assert publish(request) == dict(sentryDeployRecorded=False, posthogAnnotationRecorded=True)
    assert writes == ["sentry-token"]
    assert len(rows["hog-token"]) == 1


@pytest.mark.parametrize("mutation", [dict(functional="pending"), dict(functional="failed"),
                                      dict(deploymentSource="cloud-ssa"), dict(domain="storage"),
                                      dict(deployedAt=None, deploymentKey=None), dict(rawPayload="private"),
                                      dict(deploymentAccepted=False), dict(clusterBindingDigest=""),
                                      dict(deploymentKey="bad"), dict(environment="other"),
                                      dict(deployedAt="2026-12-23T00:00:00+00:00")])
def test_unbound_input(pilot, mutation):
    publish, report, rows, _, _ = pilot
    report.update(mutation)
    with pytest.raises(ValueError):
        publish()
    assert not any(rows.values())


def test_incomplete_lookup_and_untrusted_host(pilot):
    publish, _, rows, _, env = pilot
    env["POSTHOG_HOST"] = "https://example.invalid"
    def partial(url, token, payload=None):
        assert token == "sentry-token" and payload is None
        return [], True
    assert not any(publish(partial).values())
    assert not any(rows.values())


def test_native_receipt_and_conflicting_remote_records(pilot):
    publish, report, rows, _, _ = pilot
    report.update(deploymentSource="cloud-ssa", scenario="tenant.control")
    report["release"] = "tenant-control@"+"f"*40
    report["deploymentKey"] = digest(canonical([report["receiptId"], report["release"], "stage"]))
    assert all(publish(component="tenant-control").values())
    rows["sentry-token"][0]["environment"] = "wrong"
    rows["hog-token"][0]["deleted"] = True
    assert not any(publish(component="tenant-control").values())


def test_enabling_sentry_does_not_republish_annotation(pilot):
    publish, _, rows, _, env = pilot
    project = env.pop("SENTRY_PROJECT")
    assert publish() == dict(sentryDeployRecorded=False, posthogAnnotationRecorded=True)
    env["SENTRY_PROJECT"] = project
    assert all(publish().values())
    assert [len(v) for v in rows.values()] == [1, 1]
