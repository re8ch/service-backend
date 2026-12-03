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

## Resumable transaction protocol

`Coordinator.transactions` extends the existing SQLite connection with an
organization-scoped journal and short CAS reservations. It introduces no
controller, Kubernetes CRD, renderer or cluster writer.

```sh
operations/gitops-intent/gitops transaction status txn_<digest>
operations/gitops-intent/gitops transaction resume txn_<digest> \
  --digest sha256:<transaction-digest> --idempotency-key <stable-request-key>
```

The existing cloud-platform server mounts authenticated
`GET /v1/gitops/transactions/{id}` and `POST .../{id}/resume` routes. The initial
surface is explicitly Admin-only, scoped to `admin`, using the existing verified
identity boundary; client-supplied organization fields cannot select ownership.
The durable journal topology and required reviewed deployment inputs are in
[`TRANSACTION-JOURNAL.md`](../../platform/cloud-platform/TRANSACTION-JOURNAL.md).
Missing storage, broker, reviewed closure or fresh runtime evidence is a blocker,
never permission to dispatch without those dependencies. Source integration does
not establish that the production deployment or its public route is active.

The installed attested artifact CLI is a separate binary; these commands extend
only the existing intent client in this directory.

The main-domain workflow registers signed native publishes through
`POST /v1/gitops/transactions` and sends protected execute checkpoints to
`POST /v1/gitops/transactions/{id}/checkpoints`. Intake verifies the fixed GitHub
issuer, audience, repository, workflow, main ref and exact protected Environment.
It records Environment gate evidence without claiming the workflow actor is the
human reviewer. Execute-start binds the run and attempt before any cluster
mutation; result checkpoints from another run are rejected. Tokens travel only
in request headers and error messages do not contain upstream response bodies.

`main-domain-release` accepts certified immutable reuse through a read-only
verification job. It checks unchanged flat source and the original cosign
workflow SHA, then enters the original protected execute Environment. Reuse does
not render, build, push, sign or request a second compile/sign approval. API resume
cannot select reset, takeover, an arbitrary workflow, source or mutable tag.
Unified release remains an existing separate delivery path and is not a supported
transaction dispatcher target in this implementation.

The compiler reads the selected reviewed graph from
`operations/releases/transaction-closures/{releaseId}.json`, with exactly
`selectedContract`, `nodes` (digest-to-node mapping), `scope`, and mandatory
`consumerExpectation` (`descriptorEpoch`, bare SHA-256 `schemaHash`, and `tool`).
The expectation must match the unique consumer-schema node digest after SHA-256
prefix normalization. Missing expectations block registration; boolean probe
flags cannot substitute for fresh consumer epoch/schema evidence. Nodes use the
#4138 `dependency_closure.Resolver` contract. Structural graph, target and root
contract checks run before protected signing; final lock construction binds the
published OCI digest without rebuilding. Missing graphs leave legacy releases
outside the opt-in transaction path. Set the reviewed repository variable
`GITOPS_TRANSACTIONS_REQUIRED=true` to reject missing graphs instead. Existing
releases do not acquire fabricated graph or compatibility evidence. The checked-in
[`nonproduction fixture`](../../tests/fixtures/release-transaction/README.md) exercises
valid bundle compilation and the normal OIDC registration helper through actual
workflow intake without inventing production observations.

Runtime observation uses reviewed exact profiles, not caller assertions. The
#4138 report carries product, lock, attempt, target and original freshness data;
missing or stale observations identify the owning dependency. The #3403 consumer
contract binds the expected descriptor epoch, schema hash and tool to fresh-session
acknowledgement, representative invocation and authorization-denial evidence.

Artifact identity, dependency lock digest, transaction digest and individual
attempt IDs are distinct. Content, target binding, inventory or lock changes
create a new transaction without downstream approvals. A platform prerequisite
can satisfy the same immutable requirements without rebuilding or signing again.
The #4138 preflight adapter supplies the exact transaction and dependency lock,
freshness interval, and typed blockers with owner, evidence and next action.
Approvals bind that transaction, actor, protected stage, reviewed policy and
expiry; single-operator policy is explicit and revocation is retained.

Only short journal writes serialize. Signing, approval waits, dispatch and
observation happen outside SQLite transactions. Reservations serialize the
same cluster/authority across organizations, while independent authorities can
proceed concurrently. Every writer for a protected authority must use the same
reservation store and trusted dispatch adapter; these reservations alone do not
fence independent GitHub workflows or multiple database copies.

An attempt is reserved in AwaitingApproval before dispatch. The actual protected
Environment gate advances it to Executing; queue admission is not approval. A lost dispatch response, partial apply
or uncertain cancellation preserves its reservation and cannot be blindly
retried. Only an authenticated executor checkpoint proving no mutation can
return a denied prerequisite to a resumable state. A completed apply releases
the mutation reservation but still requires readback, a consumer probe and a
negative authorization probe. #3403 supplies the consumer adapter. Migration
compensation is a separate reviewed operation, never assumed atomic rollback.
Successful replay requires a fresh accepted-state and owned-object comparison;
an equal artifact digest alone is not proof of a no-op.

Each event records elapsed seconds in its previous state. Reproduce the bounded
recovery and concurrency measurements with:

```sh
uv run --no-project --with pyyaml --with jsonschema --with pytest \
  python -m pytest tests/test_release_transaction.py \
  tests/test_gitops_cloud_client.py tests/test_transaction_workflow.py --durations=10 -q
```

The recovery test asserts one signing stage across two attempts, and the
concurrency test uses independent SQLite connections. These are local protocol
measurements, not production deployment latency or cluster fencing evidence.
