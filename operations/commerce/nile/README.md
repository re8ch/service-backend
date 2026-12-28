# Nile sandbox release gates

This Kustomization is detached from the live payments release. It requests
zero API replicas and suspends both jobs. The image is pinned for staging only.
The backend release `main-commerce-billing-payments` is retired. The
[identity supplier](https://github.com/biziops/identity-gitops) owns the
payments release. This directory stages customer intent only.

1. Verify the [Nile image receipt](https://github.com/re8ch/cloud-functions/actions/runs/51971153971)
   for merged revision `adee442b330a44762eb833872ff2d7b16cb56c39`. The
   API, worker, signer and wallet check use one immutable image. Confirm
   pull access from the target and supplier acceptance before activation.
   Provision the service certificate and key as tls.crt and tls.key in
   nile-api-tls. Require an exact DNS SAN for nile-api.payments.svc.cluster.local.
   Give Commerce only the issuing trust chain. Verify HTTPS on port 8080 from
   Commerce with hostname verification, then exercise an authenticated read.
   The HTTPS readiness probe alone does not validate peer identity. Roll the
   API on certificate rotation and verify the served leaf after rollout.
2. Provision a dedicated managed PostgreSQL instance in payments with
   `app=nile-postgres` and `role=primary` on the single writable pod.
   The Service and ingress policy expose TCP 5432 to the three Nile service
   accounts. They do not provision PostgreSQL or storage. Check effective
   policies, backups and exactly one ready primary. Require SCRAM over TLS
   for each login only on `commerce_nile_test`. The server certificate must
   cover `nile-postgres.payments.svc.cluster.local` with a trusted CA in the
   nile-postgres-ca Secret under ca.crt. The three database clients load
   this PEM through PGSSLROOTCERT. Keep PGSSLMODE=verify-full and do not
   extend global Node trust. Restart clients after issuer rotation.
   On this dedicated instance apply approved cloud-functions SQL 046,
   sql/nile/001 and 002 in order to the fresh sandbox database. As the
   sandbox DBA run `bind-logins.sql` once, then `verify-logins.sql` with
   error-stop enabled. The first script creates passwordless login roles
   with no password authentication until a managed credential is installed.
   Bind only PGPASSWORD for each `nile_<role>_login` via its corresponding
   `nile-<role>-db` Secret. Include NILE_PAYER_UUID, NILE_REQUESTER_UUID and
   NILE_REVIEWER_UUID only for the API. Verify distinct requester and reviewer
   memberships in re8ch and the payer's control of the test supplier wallet.
3. Verify the encrypted payout wallet against its annotated public address.
   The signer pod runs wallet-check before starting its signing container.
   This check receives no database login and fails closed on key mismatch.
   Validate it with both signing and payouts disabled before funding.
   Only the signer pod receives that key. Keep the collection and supplier
   backups offline. Fund supplier and payout addresses with Nile test TRX
   and faucet USDT. Verify decimals, transfer fee budget and balances.
4. Review the supplier-owned Commerce adapter and a separate bounded Nile
   release under the identity-access domain. Use `python3 test.py` to check
   staging and `python3 preflight.py <supplier-contract.yaml>` to compare
   its repository, target, workflow, resource kinds, names and image pin.
   A disabled image intentionally fails this check. Independently verify
   the signed inventory and exact namespaced SSA/RBAC for all 12 objects,
   including four Cilium policies and three service accounts. Reject extra
   kind/name pairs and any competing writer. Verify DNS, database TLS, Nile access,
   delegated bearer authentication and denied cross-role access. Route only
   authenticated test traffic from commerce-api. Verify bearer transport
   protection before setting COMMERCE_NILE_SANDBOX=true. No public HTTPRoute here.
5. For recharge only, keep payouts disabled and the signer suspended.
   Start one API replica and the reconciliation worker. After the TLS and
   identity checks enable orders, then enable the bound checkout. The payer
   signs in the supplier test wallet. Check the confirmed Nile event against
   the order and verify exactly one 100-credit purchase with a balanced
   journal after replay. Handle a payout round trip in a separate approval.
   The one-minute jobs keep first broadcast inside the four-minute signed
   transaction lifetime. Reconciliation runs on the worker's same schedule.
6. To pause new work turn off NILE_ORDERS and NILE_PAYOUTS, suspend the
   signer and keep the worker running with NILE_PAYOUTS=false to reconcile
   prior broadcasts. Investigate unknown outcomes by original transaction
   ID. Never automatically replace a payout. Retain history across restarts.
