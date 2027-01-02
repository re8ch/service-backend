# Fifty-agent enrollment

`roster.json` retains the original ten and fixes forty additional names and
backlog responsibilities. It is desired enrollment, not a presence or readiness
report. Geology handles storage failures; weather handles observability; ocean
handles networking; biosphere handles identity, runtime and business acceptance.

The provider/operator creates and confirms each normal account through the
published account capability, adds the actual account to Re8ch and its explicitly
authorized admin organization, and obtains a separate organization-owned managed
runtime. Existing runtime identities are never recycled. No shared human bearer,
provider administrator key or identity SQL credential enters a guest.

`enrollment.py plan --inventory <private-0600.json> --output <new-private.json>`
checks a bounded inventory against all fifty source entries. The inventory holds
machine identity and runtime metadata only, with no passwords, tokens or model
keys. It must be a regular, owner-only file without symlinks or hardlinks.
Missing accounts, membership or runtime evidence remain explicit blockers.

After reviewing the exact plan commitment,
`enrollment.py candidate --inventory <private-0600.json> --output <new-private.json>
--approved-plan-hash <reviewed-hash>` prepares canonical tuples for a subsequent
signed source review. It does not execute SQL, create users, change memberships,
issue sessions or deploy. Runtime evidence commitments are inputs for that
review, not cryptographic proof of live runtime state. The native custody writer
must independently validate the exact TSI UID/provider/owner tuple.

Current source prerequisites for live scale are tracked in #4489:

- Cloud Functions SQL073 canonical targets and native Go admissions bind ten
  actual accounts. Enroll reviewed actual tuples; never replace this with a
  caller-selected UUID or email wildcard.
- SQL074 lease discovery caps results at ten. Preserve its effective-lease,
  owner/session, service-role-only and read-only guards when raising the bound.
- Trusted network/model/event delivery is initially Aurora-only. Expand fixed
  per-agent runtime/custody/Secret bindings and least-privilege permissions before
  enabling another agent; credentials remain isolated and model usage retains
  the explicit finite customer cutoff.
- The event pump validates ten original handles and managed-Cube transport only
  Aurora. Expand admission from reviewed roster data with distinct channel,
  claim, runtime and checkpoint scope, not fifty copies of one identity.
- Standing owner grants, normal refresh rotation, expiry/revocation and real
  tools/list, authorized reads/tests and task results must be verified per agent.
  The shared virtual model budget is not fifty independent spending budgets.

Tests belong in remote CI. Do not start local containers, builds or tests for
this work while the user's local-machine suspension is active.
