-- Apply through the reviewed pg-re8ch migration tool before publishing the
-- tenant-mcp revision that reads workload_subject. Existing human-owned
-- collaboration records remain valid and undelegated.

begin transaction isolation level serializable;

set local role re8ch_billing_migrator;

alter table tenant_runtime.collaboration_connections
  add column if not exists workload_subject text not null default '';

create unique index if not exists collaboration_workload_owner
  on tenant_runtime.collaboration_connections(tenant, workload_subject)
  where workload_subject <> '' and state <> 'Revoked';

commit;
