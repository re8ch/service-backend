-- B1 additive foundation only. Apply separately through the reviewed database
-- migration authority after compatibility verification; never run at startup.
-- Existing rows retain NULL journal fields: no execution history is inferred.
begin;
set local role re8ch_billing_migrator;

alter table tenant_runtime.operations
  add column if not exists journal_version smallint,
  add column if not exists actor_subject text,
  add column if not exists actor_kind text,
  add column if not exists journal_state text,
  add column if not exists admitted_at timestamptz,
  add column if not exists updated_at timestamptz;

-- This migration is replayable without relabeling existing operations.
do $$ begin
  alter table tenant_runtime.operations add constraint operations_journal_v1 check (
    journal_version is null or (journal_version = 1 and actor_subject is not null and length(actor_subject) between 1 and 200
      and actor_kind is not null and actor_kind in ('human','service') and admitted_at is not null and updated_at is not null
      and journal_state is not null and journal_state in ('Accepted','Running','ReconciliationRequired','Succeeded','Failed')));
exception when duplicate_object then null; end $$;
create unique index if not exists operations_tenant_id on tenant_runtime.operations(tenant_ref,operation_id);

create table if not exists tenant_runtime.operation_intents (
  operation_id text primary key,
  tenant_ref text not null,
  command_json jsonb not null,
  available_at timestamptz not null default clock_timestamp(),
  lease_token uuid,
  lease_owner text,
  lease_expires_at timestamptz,
  attempts bigint not null default 0 check (attempts >= 0),
  completed_at timestamptz,
  foreign key (tenant_ref,operation_id) references tenant_runtime.operations(tenant_ref,operation_id),
  check ((lease_token is null and lease_owner is null and lease_expires_at is null)
      or (lease_token is not null and lease_owner is not null and lease_expires_at is not null)),
  -- No generic parameter/result/log envelope. v1 only describes existing
  -- sandbox lifecycle actions with typed resource-generation preconditions.
  check (octet_length(command_json::text) <= 2048
    and command_json ?& array['version','action','resourceRef','serviceClass','parameters','precondition']
    and command_json - array['version','action','resourceRef','serviceClass','parameters','precondition'] = '{}'::jsonb
    and jsonb_typeof(command_json->'version') = 'number' and command_json->>'version' = '1'
    and jsonb_typeof(command_json->'serviceClass') = 'string' and command_json->>'serviceClass' = 'sandbox.runtime.v1'
    and jsonb_typeof(command_json->'action') = 'string' and command_json->>'action' in ('service_instance_suspend','service_instance_resume','service_instance_delete')
    and command_json->'parameters' = '{}'::jsonb
    and jsonb_typeof(command_json->'precondition') = 'object'
    and command_json->'precondition' ?& array['uid','generation']
    and (command_json->'precondition') - array['uid','generation'] = '{}'::jsonb
    and jsonb_typeof(command_json->'precondition'->'uid') = 'string'
    and (command_json->'precondition'->>'uid') ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
    and jsonb_typeof(command_json->'precondition'->'generation') = 'number'
    and (command_json->'precondition'->>'generation') ~ '^[1-9][0-9]{0,18}$'
    and jsonb_typeof(command_json->'resourceRef') = 'string'
    and starts_with(command_json->>'resourceRef','service://' || tenant_ref || '/')
    and substring(command_json->>'resourceRef' from length('service://' || tenant_ref || '/')+1) ~ '^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$')
);
create index if not exists operation_intents_available on tenant_runtime.operation_intents(tenant_ref,available_at)
  where completed_at is null;

create table if not exists tenant_runtime.operation_events (
  sequence bigint generated always as identity primary key,
  tenant_ref text not null,
  operation_id text not null,
  actor_subject text not null check (length(actor_subject) between 1 and 200),
  actor_kind text not null check (actor_kind in ('human','service')),
  event_type text not null check (event_type in ('Accepted','Claimed','Stage','LeaseRenewed','Outcome')),
  state text not null check (state in ('Accepted','Running','ReconciliationRequired','Succeeded','Failed')),
  code text not null check (code in ('NONE','DISPATCHING','OBSERVING','PROVIDER_REJECTED','EFFECT_UNKNOWN','OBSERVATION_CONFIRMED','PRECONDITION_FAILED','EXECUTOR_INTERRUPTED')),
  attempt bigint not null check (attempt >= 0),
  created_at timestamptz not null default clock_timestamp(),
  foreign key (tenant_ref,operation_id) references tenant_runtime.operations(tenant_ref,operation_id)
);
create index if not exists operation_events_tenant_operation on tenant_runtime.operation_events(tenant_ref,operation_id,sequence);

create or replace function tenant_runtime.protect_operation_identity() returns trigger
language plpgsql set search_path = pg_catalog as $$
begin
  if old.journal_version is distinct from new.journal_version or
     (old.journal_version is not null and
      row(old.operation_id,old.tenant_ref,old.resource_ref,old.action,old.idempotency_key,old.request_hash,
          old.actor_subject,old.actor_kind,old.admitted_at,old.created_at) is distinct from
      row(new.operation_id,new.tenant_ref,new.resource_ref,new.action,new.idempotency_key,new.request_hash,
          new.actor_subject,new.actor_kind,new.admitted_at,new.created_at)) then
    raise exception 'operation admission identity is immutable';
  end if;
  return new;
end $$;
drop trigger if exists operations_admission_identity on tenant_runtime.operations;
create trigger operations_admission_identity before update on tenant_runtime.operations
  for each row execute function tenant_runtime.protect_operation_identity();

create or replace function tenant_runtime.protect_operation_command() returns trigger
language plpgsql set search_path = pg_catalog as $$
begin
  if row(old.operation_id,old.tenant_ref,old.command_json) is distinct from
     row(new.operation_id,new.tenant_ref,new.command_json) then
    raise exception 'operation command is immutable';
  end if;
  return new;
end $$;
drop trigger if exists operation_intents_immutable_command on tenant_runtime.operation_intents;
create trigger operation_intents_immutable_command before update on tenant_runtime.operation_intents
  for each row execute function tenant_runtime.protect_operation_command();
revoke all on function tenant_runtime.protect_operation_identity(), tenant_runtime.protect_operation_command() from public;

create or replace function tenant_runtime.reject_operation_event_mutation() returns trigger
language plpgsql set search_path = pg_catalog as $$
begin raise exception 'operation commands and events are retained history'; end $$;
drop trigger if exists operation_events_append_only on tenant_runtime.operation_events;
create trigger operation_events_append_only before update or delete on tenant_runtime.operation_events
  for each row execute function tenant_runtime.reject_operation_event_mutation();
drop trigger if exists operation_intents_retained on tenant_runtime.operation_intents;
create trigger operation_intents_retained before delete on tenant_runtime.operation_intents
  for each row execute function tenant_runtime.reject_operation_event_mutation();
drop trigger if exists operation_intents_no_truncate on tenant_runtime.operation_intents;
create trigger operation_intents_no_truncate before truncate on tenant_runtime.operation_intents
  for each statement execute function tenant_runtime.reject_operation_event_mutation();
drop trigger if exists operation_events_no_truncate on tenant_runtime.operation_events;
create trigger operation_events_no_truncate before truncate on tenant_runtime.operation_events
  for each statement execute function tenant_runtime.reject_operation_event_mutation();
revoke all on function tenant_runtime.reject_operation_event_mutation() from public;
revoke all on tenant_runtime.operation_intents, tenant_runtime.operation_events from public;
grant select,insert,update on tenant_runtime.operation_intents to billing_commerce_runtime;
revoke delete,truncate on tenant_runtime.operation_intents from billing_commerce_runtime;
grant select,insert on tenant_runtime.operation_events to billing_commerce_runtime;
revoke update,delete,truncate on tenant_runtime.operation_events from billing_commerce_runtime;
grant usage,select on sequence tenant_runtime.operation_events_sequence_seq to billing_commerce_runtime;
-- The existing server-held shared runtime role is the authority. These are
-- internal tables, not PostgREST API schemas. Every library access is tenant-bound.
commit;
