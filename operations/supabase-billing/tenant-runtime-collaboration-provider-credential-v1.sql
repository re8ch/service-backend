-- Apply after tenant-runtime-state.sql and tenant-runtime-collaboration-workload-v1.sql.
-- Provider material remains in the credential broker; this stores only its opaque reference.

begin transaction isolation level serializable;

set local role re8ch_billing_migrator;

alter table tenant_runtime.collaboration_connections
  add column if not exists provider_credential_ref text not null default '';

commit;
