# Siren federation boundary

Run `lean +leanprover/lean4:v4.28.0 --run contracts/siren/Federation.lean` and
`python -m pytest tests/test_grafana_machine_identity.py`. Lean checks the
pure decision. The differential test samples the Python implementation.
Neither verifies the provenance of an input.

BiziOps owns the active tenant subject. A trusted connector must verify the
issuer, audience and subject of an authenticated login, resolve the subject to
the canonical pg-identity reference, and attest the corresponding Grafana
numeric user and organization in the same authentication transaction.
Never accept this receipt from request parameters, email matches, browser
claims, or service instance status. The current provider supplies no receipt.
An existing binding without fresh evidence fails closed. A production connector
also requires durable binding history independent of machine token readiness.

Grafana owns the existing Viewer membership. An attested, scoped organization
can receive dashboard content with a consistent native profile. This creates
no user, role, credential, or identity binding. Grafana enforces dashboard ACLs.
A successful binding alone cannot prove current session access or machine identity.

- [Generic OAuth login mapping](https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/generic-oauth/)
- [Email lookup configuration](https://grafana.com/docs/grafana/latest/setup-grafana/configure-access/configure-authentication/)
- [Grafana 13.0.1 external ID extraction](https://github.com/grafana/grafana/blob/v13.0.1/pkg/login/social/connectors/generic_oauth.go)
- [Grafana 13.0.1 user lookup DTO](https://github.com/grafana/grafana/blob/v13.0.1/pkg/api/user.go)

## Existing S3 object delegation

The same Lean command checks the Delegation proofs and executable guards
without changing the federation output. Supply canonical, literal identifiers,
a verified receipt, current membership, the authoritative grant and durable
attachment history. Scope equality includes the entire Siren binding, tenant,
provider, account and object. Only a singleton GetObject grant is accepted.
Revocation advances the epoch. Preserve history and never reuse an epoch
when renewing access. This model cannot detect replay of the entire authority
snapshot or validate provider identifier syntax.

Eligibility also requires independent provider permission and reachability.
It cannot revoke issued credentials or attest that a consumer read succeeded.
