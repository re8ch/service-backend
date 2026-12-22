"""Check effective Catalog delivery RBAC without reading secrets or applying objects."""
import argparse
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

CONTROL = "tenant-control-controller"
PROVIDER = "tenant-provider-reconciler"
WORKER = "harbor-supply-chain"
EXECUTOR = "workload-executor"
PULL = "catalog-registry-pull"
RBAC = "rbac.authorization.k8s.io"


def checks(tenant):
    ns = tenant + "-default"
    broker = "credential-broker"
    for role in ("catalog-workload-executor", PULL):
        yield CONTROL, ns, "bind", RBAC, "clusterroles", role, True
    for verb in ("get", "create", "patch", "update"):
        yield CONTROL, "", verb, "", "namespaces", "", True
        yield CONTROL, ns, verb, RBAC, "rolebindings", "", True
    for verb in ("get", "create", "patch"):
        for group, resource in (("apps", "deployments"), ("", "services")):
            yield EXECUTOR, ns, verb, group, resource, "", True
        yield PROVIDER, ns, verb, "", "secrets", PULL, True
        yield PROVIDER, ns, verb, "", "secrets", "other-credential", False
        yield EXECUTOR, ns, verb, "", "secrets", PULL, False
        yield PROVIDER, broker, verb, "", "secrets", "", True
    for verb in ("get", "list", "create", "patch", "delete"):
        yield EXECUTOR, ns, verb, "gateway.networking.k8s.io", "httproutes", "", True
        yield EXECUTOR, ns, verb, "cilium.io", "ciliumnetworkpolicies", "", False
    yield EXECUTOR, ns, "patch", "gateway.networking.k8s.io", "gateways", "", False
    yield EXECUTOR, ns, "create", "cilium.io", "ciliumclusterwidenetworkpolicies", "", False
    for name in ("harbor-workloads-supplier", "harbor-workloads-" + tenant):
        yield WORKER, broker, "get", "", "secrets", name, True
        yield WORKER, broker, "patch", "", "secrets", name, False
    yield CONTROL, ns, "bind", RBAC, "clusterroles", "cluster-admin", False
    yield EXECUTOR, ns, "create", RBAC, "rolebindings", "", False
    yield PROVIDER, ns, "list", "", "secrets", "", False
    yield PROVIDER, ns, "create", "", "secrets", "", False


def review(check):
    account, ns, verb, group, resource, name, expected = check
    api = "authorization.k8s.io/v1"
    subject = "system:serviceaccount:tenant-infrastructure:" + account
    attrs = dict(namespace=ns, verb=verb, group=group, resource=resource, name=name)
    body = dict(apiVersion=api, kind="SubjectAccessReview",
                spec=dict(user=subject, groups=["system:authenticated", "system:serviceaccounts",
                                                "system:serviceaccounts:tenant-infrastructure"],
                          resourceAttributes=attrs))
    result = subprocess.check_output(["kubectl", "create", "--raw", "/apis/" + api + "/subjectaccessreviews",
                                      "-f", "-"], input=json.dumps(body).encode(), timeout=30)
    status = json.loads(result)["status"]
    if status.get("evaluationError") or status.get("allowed") is not expected:
        return dict(account=account, **attrs, expected=expected, allowed=status.get("allowed"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tenant")
    tenant = parser.parse_args().tenant
    if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,53}[a-z0-9])?", tenant):
        parser.error("expected tenant slug with room for -default")
    matrix = list(checks(tenant))
    with ThreadPoolExecutor(max_workers=4) as pool:
        mismatches = list(filter(None, pool.map(review, matrix)))
    print(json.dumps(dict(checked=len(matrix), mismatches=mismatches)))
    raise SystemExit(bool(mismatches))
