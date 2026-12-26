import datetime as dt
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "operations/gitops-intent"))
from cloud_operations import Coordinator, Store, trusted_plan_request  # noqa: E402


COMMIT = "a" * 40
RENDERED = b"""apiVersion: v1
kind: ConfigMap
metadata:
  name: api-conformance-runner-projection-contract
  namespace: api-conformance-runners
data:
  authority: flux-system-policy-boundary
"""


class Dispatcher:
    def __init__(self):
        self.calls = []

    def dispatch(self, repository, workflow, inputs):
        self.calls.append((repository, workflow, inputs))
        return "123"

    def status(self, repository, run_id):
        assert repository == "re8ch/service-backend" and run_id == "123"
        return {"phase": "building"}


def coordinator(tmp_path, now=None):
    dispatcher = Dispatcher()
    current = now or dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
    return Coordinator(Store(tmp_path / "cloud.sqlite"), dispatcher, now=lambda: current), dispatcher


def plan(service="api-conformance-runner", environment="sandbox"):
    return trusted_plan_request(service, environment, "re8ch/service-backend", COMMIT)


def test_apply_revalidates_and_dispatches_only_reviewed_workflow(tmp_path):
    cloud, dispatcher = coordinator(tmp_path)
    value = cloud.register_plan(plan(), rendered=RENDERED)
    request = {"apiVersion": "delivery.re8ch.com/gitops-apply-request/v1alpha1",
               "planId": value["planId"], "planDigest": value["planDigest"], "idempotencyKey": "request-0001"}
    operation = cloud.apply(request, rendered=RENDERED)
    assert dispatcher.calls == [("re8ch/service-backend", ".github/workflows/unified-release.yml",
                                 {"contract": "contracts/releases/api-conformance-runner-projection.yaml", "execute": True})]
    assert cloud.apply(request, rendered=RENDERED) == operation
    assert len(dispatcher.calls) == 1
    status = cloud.status(operation["operationId"])
    assert status["phase"] == "building"
    assert status["nextAction"] == "wait for the target-cluster receipt"


def test_apply_rejects_wrong_digest_before_dispatch(tmp_path):
    cloud, dispatcher = coordinator(tmp_path)
    value = cloud.register_plan(plan(), rendered=RENDERED)
    request = {"apiVersion": "delivery.re8ch.com/gitops-apply-request/v1alpha1",
               "planId": value["planId"], "planDigest": "sha256:" + "0" * 64, "idempotencyKey": "request-0002"}
    with pytest.raises(ValueError, match="digest"):
        cloud.apply(request, rendered=RENDERED)
    assert dispatcher.calls == []


def test_apply_rejects_expired_plan_before_dispatch(tmp_path):
    initial = dt.datetime(2026, 11, 30, tzinfo=dt.timezone.utc)
    cloud, dispatcher = coordinator(tmp_path, initial)
    value = cloud.register_plan(plan(), rendered=RENDERED)
    cloud.now = lambda: initial + dt.timedelta(minutes=16)
    request = {"apiVersion": "delivery.re8ch.com/gitops-apply-request/v1alpha1",
               "planId": value["planId"], "planDigest": value["planDigest"], "idempotencyKey": "request-0003"}
    with pytest.raises(ValueError, match="expired"):
        cloud.apply(request, rendered=RENDERED)
    assert dispatcher.calls == []


def test_idempotency_key_cannot_move_to_another_plan(tmp_path):
    cloud, _ = coordinator(tmp_path)
    first = cloud.register_plan(plan(), rendered=RENDERED)
    request = {"apiVersion": "delivery.re8ch.com/gitops-apply-request/v1alpha1",
               "planId": first["planId"], "planDigest": first["planDigest"], "idempotencyKey": "request-0004"}
    cloud.apply(request, rendered=RENDERED)
    changed = dict(first, planId="pln_" + "f" * 24)
    cloud.store.put_plan(changed, cloud.now())
    with pytest.raises(ValueError, match="another plan"):
        cloud.apply({**request, "planId": changed["planId"], "planDigest": changed["planDigest"]}, rendered=RENDERED)
