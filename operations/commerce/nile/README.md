# Nile sandbox release gates

This Kustomization is detached from the live payments release. It requests
zero API replicas and suspends both jobs. Never deploy the disabled image tag.

1. Verify the Commerce workflow for re8ch/cloud-functions#231 at its merged
   revision. Record its published GHCR digest and substitute that immutable
   reference for all three workloads. Confirm image-pull access.
2. Provision a private sandbox PostgreSQL instance labelled
   `app=nile-postgres` in payments. Create only `commerce_nile_test` there.
   Apply cloud-functions SQL 046, then sql/nile/001 and 002 once as owner.
   Give separate non-owner logins membership in just nile_api, nile_signer
   or nile_worker. Bind PGHOST, PGPORT, PGUSER, PGPASSWORD and PGSSLMODE
   (verify-full, with trusted CA) through the corresponding nile-<role>-db
   Secret. Include NILE_PAYER_UUID only for the API. Verify the authenticated
   test payer controls the designated supplier wallet before binding it.
3. Verify the encrypted payout wallet against its annotated public address.
   Only the signer receives that key. Keep the collection and supplier
   backups offline. Fund supplier and payout addresses with Nile test TRX
   and faucet USDT. Verify decimals, transfer fee budget and balances.
4. Review a dedicated release contract and exact SSA/RBAC targets including
   the three network policies. Verify DNS, private database TLS, Nile access,
   delegated bearer authentication and denied cross-role access. Route only
   authenticated test traffic from commerce-api. No public HTTPRoute here.
5. Enable a single API replica and the worker first. Enable orders, then
   payouts, then signing after confirming role separation. Run the test
   round trip and record both confirmed logs and the balanced sandbox journal.
   The one-minute jobs keep first broadcast inside the four-minute signed
   transaction lifetime. Reconciliation runs on the worker's same schedule.
6. To pause new work turn off NILE_ORDERS and NILE_PAYOUTS, suspend the
   signer and keep the worker running with NILE_PAYOUTS=false to reconcile
   prior broadcasts. Investigate unknown outcomes by original transaction
   ID. Never automatically replace a payout. Retain history across restarts.
