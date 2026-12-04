# Auth Gateway custody image intent retirement

The fixed profile retires only the historical one-shot Apply image intent on
`auth/re8ch-auth-gateway`. It uses the existing Auth Gateway runtime workflow,
protected Environment, exact Deployment/ConfigMap RBAC and shared SSA executor.
It does not retire `kubectl-patch` Update fields or claim old writers cannot
exist. A future non-force old image write conflicts with the active release owner.

`retire_custody_image_intent` defaults to false and is valid only for the gateway
on reviewed main. For this explicit retirement, the signed transitional bundle produced by the
reviewed pre-signing overlay must preserve current callback/proxy values and
custody references. Default canonical compilation keeps the reviewed database
DNS hosts and is outside this same-value retirement; its runtime migration is
tracked separately in #4321. Every other declared spec value
must already match; existing release-owned fields cannot disappear from intent.
Declared associative-list entries must retain their live relative order; the
share payload also preserves the live container order. The profile first shares the unchanged current image while preserving the new
manager's complete prior intent. It then submits the old manager's exact unchanged
custody intent with only image omitted. Normal signed reconciliation changes the
image under the release manager afterwards; the old manager never writes a new
image. No force, managedFields patch, new role or alternate delivery path exists.

The source review confirms `originRecordAndRetirementReviewed: true` for this
exact retirement, based on the fixed official issue record, independently verified
live Apply fieldset/image/custody references, and the explicit review in issue 4317.
The original native stdout/receipt has not been recovered. This approval does not
claim that no future old writer can exist, and it authorizes only the old image
intent retirement through this bounded workflow. The workflow fetches the fixed
original GitHub record and checks its exact body hash. A dispatch flag alone
cannot replace the signed source policy. Missing or changed evidence fails closed.

The plan binds policy/source/bundle, target UID, non-target values and other
owners. Every ownership apply reads the actual server dry-run object first and checks
UID, complete non-target values, other owners and the expected ownership state
before permitting the live effect. It uses UID/RV preconditions without refresh/retry. Before each
ownership change, the existing release ConfigMap durably records its pending
stage, request hash and `result_unknown`; it preserves all unrelated accepted
state and prior manager intent. A lost response is recovered only when readback
proves the exact expected stage and unchanged values/owners. Otherwise the
workflow stops before normal deployment. Later default releases also check the
persisted barrier and cannot skip an unresolved handoff. Released records need a
complete fixed identity, matching target UID and actual retired image ownership;
future normal image releases do not need to match the original retired bundle. Unknown progress is never erased or
blindly resubmitted. Replaced targets/journals, changed plans, unknown fieldsets,
third image owners and changed environment references require review.

Because handoff writes the existing release journal, the gateway workflow reads
a fresh ConfigMap and hydrates its confirmed state after the barrier and before
creating the normal release operation. The final state patch uses this fresh RV;
a concurrent later edit still conflicts and is never blindly retried.

The preparation/readback output contains hashes and image/target metadata, not
credentials or the full Deployment. Secret values are never read. The helper
only reports ownership released; normal executor state, image rollout and actual
consumer regression remain mandatory before claiming runtime completion.


Canonical DNS intent retains both reviewed database hosts in NO_PROXY. This
image-only retirement does not silently deliver that Update-owned value change.
Only explicit gateway retirement compiles a transitional bundle: canonical input
must equal the policy runtime NO_PROXY plus exactly the two reviewed database
hosts, while callbacks and custody references must already equal policy. The
compiler changes only NO_PROXY back to its existing value, preserving list order
and every other declaration. Default compilation remains canonical.

The separate `custody-transition-receipt.json` records canonical and transitional
object hashes, exact compiled payload digest, policy hash and the outstanding
DNS migration [#4321](https://github.com/re8ch/service-backend/issues/4321). It is
included beside the bundle before the existing OCI signature. Generic bundle
metadata and its schema remain unchanged. After signature verification, the
retirement path validates this receipt against the immutable bundle and current
reviewed canonical source before any ownership step. It never patches signed
objects after compilation. Successful image-only retirement does not establish
that canonical DNS bypass hardening is active; #4321 owns that separate migration.

The first production preflight exposed two representation differences: the 101
source-declared environment entries had a different relative order from the
observed Deployment, and the API omitted PodSpec.hostNetwork when false. The
source now preserves the observed relative order without changing any EnvVar
value/reference. All four expansion tokens belong to the two manager RPC
variables and reference names not assigned by the Env list; reordering is
equivalent whether the unchanged external mapping supplies them or leaves them
unresolved. This does not establish the presence or value of Service/EnvFrom
inputs, which are not read for this proof.

Canonical hostNetwork remains explicitly false. Only preparation's comparison
copy interprets the fixed PodSpec.hostNetwork omission as false; true and
non-boolean values are rejected, and no other path receives default treatment.
The raw live hash, owners, UID/RV and server dry-run checks remain unchanged.
The failed preflight did not reach the profile execution function; subsequent
bounded readback observed the prior image/Ready state and no handoff journal.
That observation corroborates the rejection but is not a claim to recover all
historical effects. Runtime evidence and the retry remain tracked in #4317.

## GET-only rollout evidence and accepted verification

The normal Auth executor can complete and persist healthy state while a later
`kubectl rollout status` fails: that client requires list/watch, which the exact
Auth Role does not grant. Normal writing now captures the fixed Deployment UID
before its operation, retains the complete executor/accepted checkpoint, and
checks rollout convergence by bounded GETs only. The image and replica intent
must match the signed inventory, and every signed declared spec field must
match the live GET, including declared named-list order. Extra server-defaulted
or undeclared fields are not claimed absent; only the already reviewed fixed
PodSpec.hostNetwork absent/false interpretation applies. Generation must be observed, all updated
replicas ready/available and old replicas gone. This Kubernetes observation is
separate from workflow outcome and the generic v1 result's absent application
status; it never fills application=complete or business acceptance.

`verify_accepted` is an explicit default-off, gateway-only read-only mode, mutually
exclusive with execute, retire and adopt. It skips compile/sign and all delivery
writes. The existing protected identity GETs the fixed accepted ConfigMap and
Deployment, requires exact healthy applied/observed digest, operation and sequence,
and records the retirement journal's source revision without substituting the
observer's source or asserting binary provenance. It pulls that same immutable
accepted OCI digest, verifies its original workflow signature, validates the
transition receipt and canonical source, then GETs again and compares every
signed declared spec field, rejecting even stable preexisting declared-field
drift. ConfigMap UID/RV and
accepted-content hash plus target UID/RV/generation/spec/status must stay identical.
Only a separate verification artifact is emitted; no journal or accepted state is
patched and no SSA runs. Missing evidence or any concurrent change fails closed.
This verifies the already accepted transition, not a new canonical DNS release.
