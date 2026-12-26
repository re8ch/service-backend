# GitOps user-journey acceptance

This suite defines the smallest command contract needed by an engineer who
does not know Kubernetes. It treats `gitops` as a black box and exercises only
four verbs: `plan`, `apply`, `status`, and `rollback`.

The suite never talks to Kubernetes and never mutates a production service. A
deterministic local fake cloud records delivery writes and emits a cluster
receipt only after an operation progresses through `accepted` and `applied` to
`healthy`. A bounded consumer probe then advances it to `succeeded`. Cloud
acceptance or Kubernetes apply by itself is therefore never considered delivery
success.

Run the contract against the repository reference executable:

```sh
operations/gitops-acceptance/run.sh
```

Run it against another implementation by supplying the executable path:

```sh
GITOPS_BIN=/absolute/path/to/gitops operations/gitops-acceptance/run.sh
```

`GITOPS_BIN` is required to implement this interface and use
`GITOPS_CLOUD_URL` as its control-plane endpoint:

```text
gitops plan --file DECLARATION --target CLUSTER/NAMESPACE --output json
gitops apply --plan PLAN_ID --output json
gitops status OPERATION_ID --output json
gitops rollback RELEASE_ID --to DIGEST --approval APPROVAL_REF --output json
```

Every successful command writes one JSON object to stdout. Errors are nonzero
and sanitized. The normative fields and phase transitions are pinned in
`scenarios/user-journey.json`.

The reference executable is intentionally under `reference/`, not the
production CLI path. Its only purpose is to prove that the acceptance contract
and fake boundary are executable. A missing production CLI is never silently
skipped: CI runs the reference implementation unless `GITOPS_BIN` explicitly
selects another executable.

## Passing behavior

- Planning is deterministic and does not increment the fake cloud's delivery
  mutation count.
- Applying consumes the exact plan ID. Repeating it returns the same operation
  and does not create a second delivery mutation.
- Status distinguishes GitHub/cloud `accepted`, Kubernetes `applied`, workload
  `healthy`, and real-consumer `succeeded`. Healthy and succeeded results carry
  a same-cluster receipt binding the operation, target, observed digest,
  sequence, and observation time; succeeded also carries functional evidence.
- Rollback accepts only a previously healthy digest and requires an approval
  reference. It uses the same status and receipt path as apply.
- A stale plan or target mismatch fails before a delivery mutation.
- Status includes elapsed milliseconds so the suite measures time-to-outcome,
  and rejected commands return structured plain-language guidance.
- No command needs kubeconfig, shells out to `kubectl`, or prints fixture secret
  sentinels.

The fake cloud is a contract fixture, not an emulator of the Cloud SSA
executor. Executor authorization, SSA ownership, bundle validation, health and
durable rollback remain covered by `tests/test_ssa_release_executor.py`.
