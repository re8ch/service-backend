# Farseer gallery reader approval input

This is an inactive review package. No workflow reads it or issues a login.
Keep the owner projection in #6172 exclusive to the first-install migration.

1. Bind the current UID of the exact reviewed instance to the provider's
   database_identity output and verify the live owner. Require the schemas to
   be absent before initial install. Reject an existing unmanaged cluster role
   or competing membership. Reserve the fixed group for this instance only.
   The owner migration installs the reviewed RPC and grants the group USAGE
   on farseer_api and EXECUTE on that exact overload.
2. After review of the migration digest, allow only the dedicated NOINHERIT
   login, CONNECT on this database and SET ROLE to that group without admin
   option. In a transaction with search_path fixed to pg_catalog, bind the
   derived database name as the sole verify.sql parameter. Require exactly
   one true result. Reject missing rows, NULL, exceptions and privilege drift.
   Test SET ROLE and the RPC as the restricted login before publishing any URI.
   PUBLIC privileges, including CONNECT on another database and TEMP on this
   one, can block issuance. Never change another tenant or a shared default
   to satisfy the check.
3. Before activation, implement broker lifecycle and rotation under separate
   review. Bind provider, tenant, type and instance UID. Publish only uri into
   the exact empty target after acceptance. Block issuance on drift, disable
   login and terminate its sessions on suspension, and remove the binding
   before deletion. No provider code, chart inclusion or runtime approval is
   supplied here.
