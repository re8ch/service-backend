# Siren payment credential preflight

Run `python3 operations/releases/tenant-platform-bootstrap/siren-payment-credentials/preflight.py`
from the repository root with read access to environment policy and Actions
secret metadata. The only source is the main-only GitHub Environment
`biziops/identity-gitops/release-executor-identity-access`. Each key in
`TARGETS` maps to the environment secret named `SIREN_<key>`. The two targets
are `payments/siren-stripe-live` and `payments/siren-paypal-live`.

Exit 1 means injection remains blocked, including when all names exist.
Exit 2 rejects arguments. The check cannot verify values, ownership, runtime
installation or provider readiness. It reads no credential values.

The bounded cloud SSA executor currently excludes Secret payloads. Under
[#5717](https://github.com/re8ch/service-backend/issues/5717) this profile
only checks metadata. A reviewed platform injection capability is required
before any materialization. Keep supplier references and deployment in
identity-gitops. Never put credential material into release bundles or logs.
