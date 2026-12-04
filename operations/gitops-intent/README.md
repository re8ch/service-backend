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

## Ephemeral browser login

Use the dedicated public GoTrue CLI client and your normal administrator login.
On macOS, `--existing-browser` opens a tab in an already running Chrome window;
it refuses to start a browser or create a window. Omit that option to use the
normal default-browser opener.

```sh
operations/gitops-intent/gitops login --existing-browser -- transaction status txn_<digest>
operations/gitops-intent/gitops login --existing-browser -- transaction resume txn_<digest> \
  --digest sha256:<transaction-digest> --idempotency-key <stable-request-key>
```

The issuer is `https://db-rw.re8ch.com/auth/v1`; `auth.re8ch.com` is its
existing User Hub login and consent UI. The adapter uses PKCE S256 and a fresh
random state/verifier. GoTrue requires an exact registered redirect, so it binds
only `127.0.0.1:43821/callback/gitops`; an occupied port fails without selecting
another callback. It requests only `openid`, with no offline access.

The fixed native client is `2892bd14-c8f5-5c34-8eff-dddc446e55f5`.
Its access-token hook preserves `aud=authenticated` for GoTrue/PostgREST
compatibility and adds a signed `resource_audience` of
`https://operate.tools.re8ch.com/v1/gitops` and `token_use=access` only for that
client. The existing signature-verifying identity RPC also checks the real
OAuth session and current platform-administrator membership; neither generic
DB tokens nor ID tokens can authorize these commands. These tokens are accepted
only at transaction/observation/consumer and fixed dispatch routes, not general
MCP or Kubernetes endpoints. The legacy client/issuer remains compatible there.

The access token lasts about five minutes and is passed only in memory as
`GITOPS_TOKEN` to the fixed intent client child process. It is never printed,
placed in command arguments, written to a file or clipboard, or exported to the
parent shell; refresh tokens are discarded. Nothing is cached between commands.
The environment of the child is still visible to privileged local processes;
run this on your trusted workstation and close the login window afterward.

The default API origin is `https://operate.tools.re8ch.com`.
`GITOPS_CLOUD_URL`, when set for this adapter, must name that reviewed HTTPS
origin (no userinfo, extra port, query or path). Additional hosts require an
explicit reviewed allowlist change. Redirects and inherited HTTP proxies are
disabled for credential-bearing requests. The adapter can run only existing
intent commands, never an arbitrary executable. Login expires after ten
minutes; interruption, denial and timeout close the callback listener. A resume
request asks for the existing protected workflow approval and does not bypass it.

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
Unified release transaction dispatch is supported only for the reviewed
`api-conformance-runner-projection` sandbox contract, preserving its original
workflow signer, protected Environment and executor authority. Other unified
contracts remain outside this opt-in transaction path.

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

Completed sandbox transactions accept `transaction resume` as a verified no-op only
when the accepted artifact and owned projection still match. A consumer proof
keeps its original timestamp and expires after 60 seconds. If a fresh probe is
needed, the journal reserves one verification Run per idempotency key through
the existing conformance controller; execution attempts and approvals stay fixed.
`disposition: verification-pending` means verification is incomplete. Read
`noopVerification.state`, `elapsedSeconds` and blockers in status; poll a known
Pending request with the same key. OutcomeUnknown, drift or HTTP409 requires
inspection and must not trigger an automatic new key or execution retry. Only
`disposition: no-op` proves completion. Different keys are not coalesced.

If publication was signed but journal registration failed, inspect the retained
registration evidence and durable transaction before running anything again.
The sandbox native workflow accepts `reuse_digest` with its original
`reuse_source_commit`: it verifies that signature/source, pulls the existing
metadata once and recovers registration within the original protected execute
job. It does not compile or sign the artifact again. Registration diagnostics
retain only the fixed phase, HTTP status and known machine code; an unknown
response must not be treated as proof that nothing was persisted.
