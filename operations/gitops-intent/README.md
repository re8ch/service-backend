# GitOps intent plan

This read-only entrypoint resolves a friendly service and environment through
the reviewed `profiles.yaml` catalog, renders its existing ReleaseContract
source and applies the same bounded object validation as immutable Cloud SSA
bundles. It does not contact GitHub or Kubernetes and cannot apply a plan.

```sh
operations/gitops-intent/gitops plan \
  --service api-conformance-runner \
  --environment sandbox
```

Use `--output json` for automation. The plan and plan ID are deterministic for
the source commit, reviewed contract and rendered inventory. A profile always
names an exact ReleaseContract; missing services, environments or target
clusters fail closed without a default-cluster fallback.

`cloud_operations.py` is the durable cloud-side boundary for applying a
registered plan. It accepts only the plan ID, exact digest and an idempotency
key, re-renders the reviewed profile before dispatch, and can dispatch only the
workflow pinned by that contract on `main`. It never receives kubeconfig and
does not call Kubernetes. Status remains non-successful until a target-cluster
receipt is present; a successful GitHub run alone is not runtime health.

The existing `unified-release` workflow does not yet expose safe reuse of a
previous healthy artifact digest. The coordinator therefore does not simulate
rollback by rebuilding current `main`. Rollback must fail closed until the
reviewed workflow accepts a history-bound digest through the same protected
Cloud SSA execution path.
