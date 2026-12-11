# Independent runtime database first establishment

This is the fixed initial inventory for service-backend #4665, continuing #4364.
It uses the existing native initializer, signed publisher and adopted database.
It installs no shared tenant-api and contains no credential values.

The profiles run in this order:

| Profile | Exact authority |
|---|---|
| `initial-independent-runtime-projection-access` | New provider Role/Binding: get/patch only the two `*-database` projections. New Agent Group Role/Binding: get/patch only the two existing database instances. |
| `initial-independent-runtime-custody-access` | New provider Role/Binding: get/patch only `postgresql-catalog-read-adapter` and `postgresql-runtime-source-broker`. |
| `initial-independent-runtime-inventory` | Two empty Opaque projections and two fixed Requested instances, plus its accepted-state journal. |

All three force allowlists are empty; no existing Role is modified. Provider
bindings target the existing `tenant-infrastructure/postgresql-provider` SA.
The recurring instance writer is Group `re8ch:release-executor:agent-runtime`;
it receives no create, status, Secret or RBAC authority. The inventory profile
initializes new objects with the existing tenant-infrastructure Agent field
manager, following the established native journal-install handoff pattern.
This does not impersonate an existing field owner or take over existing fields.

Publish each profile on merged main with `execute=false`, retaining its signed
digest and successful publisher receipt. Establish the exact-inventory and
competing-writer window described in `fixed-native-initial-establishment.md`.
Use the existing audited SSH broker and the fixed verified native owner; do not
copy a kubeconfig or supply credential values. Plan/apply the two access profiles
first. The inventory plan verifies both accepted receipts, exact grants and UID
bindings, the provider SA, namespace and any already-owned objects.

The window must prove that other controlled writers cannot create these exact
new names. The existing native lock serializes native initial profiles. Non-Secret
objects retain SSA creation so their recurring owner keeps Apply ownership;
POST-created Update ownership must not be mistaken for an SSA handoff. An object
observed before first acceptance is rejected even when labels and fields match.
An apply UID must still match the first readback and later accepted replay.

Secret GET and create-only POST use a private Unix-socket kubectl proxy with only the
two fixed resource names; POST returns a conflict instead of adopting an existing name. Every response must be PartialObjectMetadata; there
is no ordinary JSON fallback. Bodies contain no `data` or `stringData`. The
provider may populate values concurrently without this initializer reading,
persisting, clearing or replaying them. Credential custody is never precreated;
the existing provider generates it through its existing create authority.

After inventory acceptance, add the same two existing instances to the Agent
domain source/contract, retaining `requireExisting=true` and the same field
manager. Source projection values remain provider-owned. Persisted object UIDs
and dependency identities are mandatory on initial accepted replay, which makes
no writes. A changed instance lifecycle or rotation belongs to the steady-state
Agent writer; the initializer must not restore an older lifecycle. Unknown or
partial outcomes retain the existing in-flight marker and require evidence-based
reconciliation, never an automatic repeat.

The generated existing Cube activation contract's code guard changes whenever
the shared initializer changes. Its hash update is mechanical source binding;
this delivery does not publish or execute that Cube profile.

Initial receipts establish scope and field ownership only. Provider Ready,
independent Catalog publication/binding/caller delegation, source grant expiry
and cleanup, and real consumer acceptance remain separate checks in #4364.
