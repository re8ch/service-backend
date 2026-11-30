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

Rollback accepts an explicit authenticated receipt, never an arbitrary digest.
The coordinator requires the candidate to be an earlier healthy and functional
receipt for the same service, environment, cluster and binding, then signs a
ten-minute authorization. `unified-release` verifies that authorization against
the current accepted-state sequence and signed history before pulling the
immutable artifact. It never rebuilds current `main` as a substitute for the
requested rollback, and bounded Cloud SSA remains the only cluster writer.
