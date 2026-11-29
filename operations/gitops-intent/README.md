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
