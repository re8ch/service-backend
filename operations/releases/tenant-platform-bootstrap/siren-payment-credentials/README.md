# Siren payment credential preflight

Run `python3 operations/releases/tenant-platform-bootstrap/siren-payment-credentials/preflight.py`
from the repository root. The only credential source is the main-only GitHub
Environment `biziops/identity-gitops/release-executor-identity-access`. Each
key in `TARGETS` maps to the environment secret named `SIREN_<key>`.
The two targets are `payments/siren-stripe-live` and `payments/siren-paypal-live`.

The diagnostic uses the authenticated GitHub CLI to check branch protection
and the names of the five inputs. With a matching source policy it also uses
the current kubectl context. It checks the Kubernetes Service UID against
the reviewed re8ch cluster binding before any further cluster queries.
The only subsequent reads cover two release state ConfigMaps, the isolated
ServiceAccount UID and the payment Deployment's environment references.
It never requests a Kubernetes Secret, changes a grant or prints raw responses.

Read `reason` for the first gap and `stages` for independent observations.

- `source_names` reports listed or missing names. Values remain unverified.
- `guard_receipt` and `target_receipt` report the recorded release outcome,
  inventory and digest agreement. The target receipt records initial empty
  objects. Neither receipt proves current object ownership or content.
- `writer_identity` reports the presence of the named account. This does not
  establish exclusive access, an active grant, or a working delivery service.
- `consumer_references` checks the five named env-to-key references. An
  optional reference can exist even when no value has reached the process.
- `signed_delivery` and `consumer_use` require independent custody and
  application evidence. This diagnostic leaves both unverified.

`unknown` denotes a failed or unavailable observation. An `absent` receipt means
the release ConfigMap was not found. An `incomplete` receipt means its
ConfigMap exists but lacks either accepted state or the last result.
In both cases check the installation record before any retry. A partial
installation can leave both target objects in place. The CLI returns 1 for both `incomplete` and `metadata_observed`
to keep the activation gate closed, and 2 for arguments. Never put
credential material into release bundles or logs.

Binding v2 accepts the three Stripe keys and only the PayPal client ID
and secret. The PayPal app, merchant and two webhook IDs belong in the
billing configuration. Old approval digests and the six-key guard cannot
be reused. Require an independently reviewed v2 guard (#5751) before use.

## Permission review and bootstrap dependencies

`permission-proposal.json` is inert review data. No Kubernetes manifests,
workflow registration, identity mapping or grant are included. The protected
supplier OIDC claims identify the only eligible trigger. Validate the signed
token, expiry, exact claims and approved immutable release revision at the
trusted executor boundary. Do not accept a caller-selected resource or patch.

Before activation the platform owner must independently review these changes.

1. Isolate the proposed writer inside bounded cloud SSA. The shared
   `re8ch:release-executor:identity-access` group also includes the reconciler
   in `platform-root-seed/authentication-after-biziops.yaml`. Neither it nor
   the triggering job may receive this RBAC grant or a writer token.
2. Bootstrap both empty Opaque Secret objects through approved platform
   authority and verify exclusive ownership. [Kubernetes RBAC](https://kubernetes.io/docs/reference/access-authn-authz/rbac/#referring-to-resources)
   cannot restrict top-level create by name. Only the proposed isolated
   executor may patch the two existing names. Reject creates, unrelated keys,
   type or metadata changes and conflicts via admission and executor checks.
   Verify effective denial of get/list/watch/create/update/delete and every
   other target. No manual cluster writes.
3. Implement a dedicated internal apply path with fixed Environment key
   mapping from `TARGETS`. The generic executor reads existing versions and
   requests full JSON output. A [PATCH response](https://kubernetes.io/docs/reference/access-authn-authz/authorization/)
   can disclose the object even without get. Require metadata-only responses,
   discard all bodies and diagnostics, prevent request/response body logging
   including audit, and retain only status receipts. Never pass material
   through manifests in Git, artifacts, process arguments or standard output.
4. Verify those controls with synthetic fixtures and negative authorization
   checks before a separately approved activation. Keep this preflight blocked
   until that capability has independent evidence.

## Isolated executor primitive (#5720)

`bounded_writer.apply_once(bootstrap, receipt_id)` is an unregistered internal
component. It has no CLI, HTTP route, workflow, default adapter or active
identity. The only job input is a receipt UUID. Never run it in a supplier job.
A trusted in-cluster bounded executor must provide the `IsolatedBootstrap`
adapter and protect its process from untrusted code, request tracing, debug
hooks, body capture and core dumps. Mount the reviewed cluster CA at the
standard service account CA path. Do not mount a broad default token.

## Isolated delivery adapter (#5751)

The platform custodian calls `isolated_delivery.deliver(receipt_id, signed=...,
signature=..., oidc=..., inputs=...)` inside the isolated executor. Only the
receipt UUID comes from dispatch. The custodian obtains the workflow token
through authenticated transport. It supplies the protected input bytes in
memory from a separately approved source at delivery time. GitHub Environment
secret metadata cannot retrieve those bytes. Neither an input transport nor
a live registration is installed here.

Use Python with cryptography 50.0.2. Mount read-only trust under
`/var/run/siren-writer/trust`. The platform maintains GitHub issuer keys in
`github-jwks.json` and a dedicated raw Ed25519 approval verification key
in `approval.pub`. Refresh trust from the issuer independently of callers.
Project only the isolated writer's short-lived token at
`/var/run/siren-writer/identity/token`. Provision one durable SQLite ledger
at `/var/lib/siren-writer/receipts.sqlite` with
`CREATE TABLE spent(receipt TEXT PRIMARY KEY)` before enabling a single
executor. All restarts must reuse that ledger. Never run replicas with
independent ledgers or restore a snapshot during an approval window.

The independent owner signs the exact JSON bytes of the grant accepted by
`bounded_writer._approved`, omitting claims. Include the receipt UUID,
`exclusive_identity` set to true, `source` equal to
`biziops/identity-gitops/release-executor-identity-access`, and `versions`
mapping each exact Environment name to a lowercase SHA-256 hex digest of
its bytes. Keep this entire approval private. Sign only after verifying
admission, exclusive writer identity, revision, workflow run and object
version. The adapter derives claims from the verified GitHub token, verifies
input versions, then consumes the receipt transactionally before any patch.
See `tests/test_siren_isolated_delivery.py` for executable synthetic fixtures.

The internal writer sends one [SSA PATCH](https://kubernetes.io/docs/reference/using-api/server-side-apply/)
to the in-cluster API and requests [metadata only](https://kubernetes.io/docs/reference/using-api/api-concepts/#metadata-only-fetches).
Admission must deny creation and changes outside the approved Opaque keys
even if the object disappears during execution. Record only the receipt ID
and status. `accepted` means HTTP 200 for that update, without evidence of
application readiness. On `unknown` reconcile through the platform owner
before a fresh approval. Never replay a spent receipt. An object conflict or
`rejected` requires a new reviewed attempt. No automatic retries or rollback.

Inside the isolated custodian, call isolated_delivery.approval_request with the
verified live target UID and resource version, admission and identity observations,
and the supplier token and inputs. Never accept observations from the supplier.
Keep the returned unsigned bytes in memory for independent review. The signer
must check the observations independently. Return the signature over those exact
bytes and use their receipt for deliver. A request cannot spend a receipt or
authorize access. Discard expired requests and recheck the target before retrying.
