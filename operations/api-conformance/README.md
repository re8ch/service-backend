# API conformance system

This controller runs bounded Schemathesis checks from reviewed
`APIConformanceTarget` declarations. Discovery never authorizes execution. A
target must pin its OpenAPI SHA-256, allowlisted hosts, operation IDs, canary
tenant, and cleanup contract before mutation testing is accepted.

The runner has no Kubernetes service-account token. It emits one sanitized JSON
line; the controller records the latest status on `APIConformanceRun` and sends
the result to the owning repository as a Check, workflow artifact, and one
rolling regression issue. Response bodies, headers, credentials, and replay
commands are never persisted.

GitHub publication is disabled fail-closed until the SOPS-managed Secret
`api-conformance-github-app` exists with `app-id` and `private-key.pem`. Each
target supplies its non-secret installation ID. The App needs Metadata and
Contents read plus Actions, Checks, and Issues write; it must not receive
Contents write or Administration.

The pilot App is `5307513`, installation `171153917`, scoped to
`re8ch/cloud-functions`. The controller independently pins that mapping and
requests repository-scoped installation tokens with explicit permissions. It
verifies repository installation and commit identity before publication and
rejects GitHub API redirects. Discovery remains opt-in (`DISCOVERY_ENABLED`)
and is disabled until its outbound policy and onboarding review are complete.

`encrypt_app_secret.py` imports an owner-readable local key through an in-memory
pipe into SOPS. It never writes decrypted YAML, prints keys, or overwrites an
existing encrypted output. The GitOps Secret lives under `clusters/re8ch/secrets`.
Installing this Secret does not activate any suspended target or imply that the
OIDC result proxy, short-lived service credentials, or canary fixtures are ready.

The result proxy pins the GitHub OIDC `workflow_sha` of the product repository's
default-branch result workflow in `result-runtime.yaml`. A `workflow_dispatch`
run uses the current default-branch commit, even when its report refers to an
older tested image commit. Rotate this pin in the same GitOps rollout as a
product-branch advance; otherwise redemption fails closed and the service
repository receives neither a Check nor an artifact. Confirm the exact
`cloud-functions/master` SHA before changing the pin.

Production mutation targets use only `schemathesis-canary*` tenants. Financial
fixtures must compensate with immutable reversal entries; they never delete
ledger history or call a real payment provider.

Every new run snapshots publication repository, branch, installation, commit,
image and schema digest in immutable `spec.publication`. Manual requests must
include the exact reviewed snapshot; legacy runs without it cannot publish.
The controller strictly projects runner JSON before persisting or publishing it.
Changing a target while a run finishes cannot redirect that run's publication.

`RESULT_DELIVERY_MODE=oidc` prepares a one-hour `status.delivery` envelope and
dispatches only `run_id`. `RESULT_REPOSITORY_BINDINGS` is a reviewed mapping from
repository to immutable `repositoryId`/`ownerId`; missing entries fail closed.
The default remains `dispatch` until the OIDC receiver and proxy are deployed.
Delivery initialization occurs only while completing a Running run, never when
retrying publication; a consumed claim must never be reset. Failed publication
is recorded on the run and requires inspection rather than blind redispatch.

Run creation and Job submission are not a transaction. The controller retains
the target/global concurrency lock for Pending scheduled runs and Starting
runs, persisting Starting before submitting a Job. A lost response cannot cause
another mutation after restart. Completed Jobs in these phases are collected
normally. Recovery of a missing Job requires complete successful Job lists from
both the runner and legacy controller namespaces, including all pages. A Run
must be older than the maximum Job deadline (930 seconds) plus a conservative
600-second grace, measured from its creation or later recorded start. Missing,
forbidden, timed-out, malformed or incomplete reads never prove absence. Recent
Starting runs and manual Pending requests retain their locks.

A confirmed orphan becomes Failed with unknown execution; it is never a passing
check or a newly measured read. Replacement reviewed reads may then be scheduled.
Mutation orphans first persist mutationBlocked/unknown_requires_review on the Run
and target before releasing their slot. Retained Run blocks are restored if a
target is recreated or its block was not persisted. Explicit review must resolve
the retained Run and target block before mutation scheduling can resume; recovery
never resends an unknown mutation. Historical results publish only through their
own immutable v1 snapshot and cannot update acceptance status for a changed
target. Acceptance writes also require the observed target resourceVersion, so
an update racing with publication is rejected instead of relabeled as current. Legacy Runs without that snapshot fail publication closed.

The result proxy is a system workload in `auth`, reusing its existing kubelet
Harbor pull reference without mounting that credential in the container. Its
ServiceAccount has only named Run GET and Run status PATCH in
`api-conformance-system`, with no Secret/business-data access. The legacy
`POD_NAMESPACE` setting denotes that Run storage namespace here.
The public route is only `/api-conformance/v1/reports` on the existing API
Gateways. GitHub issuer egress is fixed. The receiver workflow SHA is pinned:
review and update it when the cloud-functions master revision changes, before
dispatching reports. Do not weaken the pin or allow arbitrary workflow refs.

The initial identity, payment/Credits, and Commerce targets are committed in a
suspended state. This is intentional: the product schema commit must be merged
and deployed, the repository-scoped GitHub App installation must exist, and a
dedicated canary credential plus reviewed cleanup/reversal fixture must be
provisioned before a target may be enabled. Merely changing `suspend` is not
enough for either mutation target: validation still rejects generated writes
until `allowGeneratedMutations` and a cleanup contract are reviewed together.

Historical v1 checks are run-qualified advisory records. Passing records are
neutral, not the fixed current-target success check; receipt publication does
not close a shared regression issue. Automatic recovery requires the separate
execution-policy-bound acceptance protocol and a successful current-target CAS.
The OIDC result workflow must preserve the same historical/advisory semantics;
its consumer upgrade and pinned workflow revision are coordinated separately.

Failure diagnostics are stored separately in `APIConformanceRun.status.failureEvidence`
before repository publication. A Job-owned, unique terminal runner Pod supplies
its UID, process exit status and a bounded report or termination message. Missing
Pods, invalid ownership, unavailable logs and invalid reports remain explicitly
classified; synthetic fallback counters do not establish engine execution. The
legacy runner's class-only early error is retained with `stage: unknown`, without
inventing schema observations or case coverage. Mutation uncertainty stays blocked.

New runner source emits a sanitized v1 failure receipt with a finite stage/error
class, whether the engine actually started, whether an engine report exists, and
expected/observed schema hashes when available. Partial case counts come only from
an available engine report. The same bounded JSON is written to the container
termination log when it fits, preserving an alternate collection path. No request,
response, raw exception, URL query or credential is retained. This does not recover
historical Pod evidence that has already disappeared or prove a schema-drift cause.

The controller and its updated `contract.py` must be delivered together using
required versioned ConfigMap keys; upgrading just the controller with the prior
contract is incompatible. The current sealed v1 runner remains supported, and its
image need not be changed to persist the legacy error class and Pod observations.
A later independently signed runner image enables the richer stages. Failure
diagnostics remain local Run status: the existing sanitized v1 result, receiver,
proxy and historical/advisory publication contract do not change. Result delivery
failures are tracked separately from execution failures.

## Fixed manual Identity read intake (disabled preparation)

`platform_conformance_read_request` and `POST /platform/conformance/read-requests`
accept only `idempotencyKey` for `identity-public-denial-contract`, mode `read`.
The existing Go identity authority must verify a human subject, active `admin`
organization, `OrganizationRef=admin`, admin role and independent PlatformAdmin
grant. A caller-supplied tenant/header, service flag or native CLI identity never
creates that scope. No user-supplied command, result, Run UID or status is accepted.

This depends on B1's PostgreSQL operations/intents/events and the separately
reviewed `tenant-conformance-read-journal.sql` migration. It adds no SQLite
business state. v1 sandbox command bytes/hashes and service-only workers remain
unchanged. The first request snapshots the fresh material target UID, generation,
spec hash and exact source/image/schema/publication pins in a typed v2 command.
Its initial resourceVersion is immutable admission observation in the same PG
transaction, outside the command hash. The key binds that first snapshot:
status-only RV changes and later material changes return the original receipt.
A new snapshot requires a new key. An unexecuted original request still needs a
fresh material precondition; changed targets cannot redirect its execution.

Go owns admission, lease fencing and all operation outcomes. The existing Cloud
Platform runtime role receives only an operation ID. Every runtime action obtains
its fixed scope/command from a required reviewed Go callback origin using the
original user bearer. Creation additionally consumes one durable dispatch grant. After code-feature
and server dry-run validation, the runtime rechecks the original live PG lease
and attempt immediately before POST; a successor reconciliation attempt cannot
reuse that dispatch.
A lost/expired dispatch can only GET the same deterministic Run name, even when
that Run is absent. The Run stores its operation/target binding in immutable `spec.operationBinding`;
annotations provide trace references only. Producer server dry-run must retain
that entire binding before creation, so an old CRD that prunes it fails closed.
The controller checks binding both before execution and before promoting current
target status/streak; existing v1 manual Runs retain their protocol.

Only a server-owned fresh provider GET can persist accepted Run UID/ref. A
`Succeeded` operation means that immutable Run creation was confirmed, with
`verificationScope=immutable-run-acceptance` and `businessVerified=false`; it
never means Schemathesis passed, publication succeeded, DNS migrated or a fresh
OAuth lifecycle passed. A replay returns historical acceptance evidence, not a
claim that the original Run is still present. Result/publication evidence stays
on the Run under the existing v1 protocol.

Both services default closed unless `CONFORMANCE_READ_INTAKE_ENABLED=true`.
Cloud additionally requires `conformance-read-authority.json` in the reviewed
image to enable the profile and name one exact Go origin. It currently contains
`enabled=false` and `journalOrigin=null`; environment variables cannot enable or
replace that authority. `CONFORMANCE_READ_JOURNAL_ORIGIN` must equal the reviewed
HTTPS/internal Service origin. Redirects and proxy substitution are disabled.
There is no inferred ToolHive address and no borrowed service/native CLI token.
The actual Go callback Service/route reachability, same-user verification,
separate PG migration, primary-authority CRD schema upgrade, approved
Go/Cloud/controller versions and published tool must all be delivered and read
back before enabling this profile. Activation reads the Ready Deployment and its
current ReplicaSet-owned Pod, required versioned controller-code item, and actual
`/app/controller.py` hash using one fixed read-only `sha256sum`, then checks Pod
and Deployment identities/versions stayed stable. The expected hash comes from
the controller source packaged in the approved Cloud image; a CRD alone or an
old Ready controller cannot authorize a new Run. Local
PG/HTTP/Kubernetes fixtures prove the protocol; they do not establish those
production dependencies or real business conformance.

Local full-stack fixtures use a real Python controller Pod with no Target-list
or Job-create RBAC, so code/feature checks run without executing external tests.
They verify Run creation, immutable binding, lost-response reconciliation, old
CRD pruning and unsupported controller rejection; they do not claim an actual
Schemathesis run or GitHub publication completed.
