-- B1 is a prerequisite. Apply only via the reviewed migration authority,
-- never at startup. Existing v1 commands/rows and append-only guards are retained.
begin;
set local role re8ch_billing_migrator;
-- Admission observation is immutable history, not part of command identity.
-- Status-only Target resourceVersion changes never change the request hash.
alter table tenant_runtime.operations add column if not exists admission_resource_version text;
do $$ begin
 alter table tenant_runtime.operations add constraint operations_conformance_observation check(
  (admission_resource_version is null or (tenant_ref='admin' and action='conformance_read_request' and admission_resource_version ~ '^[1-9][0-9]{0,29}$'))
  and (journal_version is null or action<>'conformance_read_request' or admission_resource_version is not null));
exception when duplicate_object then null;end $$;
create or replace function tenant_runtime.protect_operation_admission_observation() returns trigger
 language plpgsql set search_path=pg_catalog as $$
begin
 if old.admission_resource_version is distinct from new.admission_resource_version then
  raise exception 'operation admission observation is immutable';
 end if;
 return new;
end $$;
drop trigger if exists operations_immutable_admission_observation on tenant_runtime.operations;
create trigger operations_immutable_admission_observation before update on tenant_runtime.operations
 for each row execute function tenant_runtime.protect_operation_admission_observation();
revoke all on function tenant_runtime.protect_operation_admission_observation() from public;
do $$ declare old_name text; n integer; begin
 select count(*),min(conname) into n,old_name from pg_constraint
 where conrelid='tenant_runtime.operation_intents'::regclass and contype='c'
 and (conname='operation_intents_typed_command_v2' or (pg_get_constraintdef(oid) like '%sandbox.runtime.v1%' and pg_get_constraintdef(oid) like '%command_json%'));
 if n<>1 then raise exception 'expected exactly one B1 typed constraint'; end if;
 execute format('alter table tenant_runtime.operation_intents drop constraint %I',old_name);
end $$;
alter table tenant_runtime.operation_intents add constraint operation_intents_typed_command_v2 check(coalesce((octet_length(command_json::text) <= 2048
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
    and substring(command_json->>'resourceRef' from length('service://' || tenant_ref || '/')+1) ~ '^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$') or (tenant_ref='admin' and octet_length(command_json::text)<=2048
 and command_json ?& array['version','action','resourceRef','serviceClass','parameters','precondition','conformance']
 and command_json-array['version','action','resourceRef','serviceClass','parameters','precondition','conformance']='{}'::jsonb
 and jsonb_typeof(command_json->'version')='number' and command_json->>'version'='2'
 and command_json->>'action'='conformance_read_request'
 and command_json->>'resourceRef'='conformance://admin/re8ch/identity-public-denial-contract'
 and command_json->>'serviceClass'='platform.api-conformance.read.v1'
 and command_json->'parameters'='{}'::jsonb
 and jsonb_typeof(command_json->'precondition')='object'
 and command_json->'precondition' ?& array['uid','generation']
 and (command_json->'precondition')-array['uid','generation']='{}'::jsonb
 and jsonb_typeof(command_json->'precondition'->'uid')='string'
 and command_json->'precondition'->>'uid' ~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
 and jsonb_typeof(command_json->'precondition'->'generation')='number'
 and command_json->'precondition'->>'generation' ~ '^[1-9][0-9]{0,18}$'
 and jsonb_typeof(command_json->'conformance')='object'
 and command_json->'conformance' ?& array['scopeKind','clusterRef','targetRef','targetSpecSha256','publication']
 and (command_json->'conformance')-array['scopeKind','clusterRef','targetRef','targetSpecSha256','publication']='{}'::jsonb
 and command_json->'conformance'->>'scopeKind'='platform'
 and command_json->'conformance'->>'clusterRef'='re8ch'
 and command_json->'conformance'->>'targetRef'='identity-public-denial-contract'
 and jsonb_typeof(command_json->'conformance'->'targetSpecSha256')='string'
 and command_json->'conformance'->>'targetSpecSha256' ~ '^sha256:[0-9a-f]{64}$'
 and command_json->'conformance'->'publication'='{"repository":"re8ch/cloud-functions","commit":"7036d6c546ee28281ed956dd9c649f3972e7ea1c","branch":"master","imageDigest":"sha256:459e5c72a9163514ad85c226cd84f61614a155712b1c5c94bf3ed8a1a97f8138","schemaSha256":"1b56678cc792a5df52cab791bca88670b1fb5b9e13ea2bd4fbfc866680982878","installationId":"171153917"}'::jsonb),false));
do $$ declare old_name text; n integer; begin
 select count(*),min(conname) into n,old_name from pg_constraint
 where conrelid='tenant_runtime.operation_events'::regclass and contype='c'
 and (conname='operation_events_typed_code_v2' or (pg_get_constraintdef(oid) like '%DISPATCHING%' and pg_get_constraintdef(oid) like '%EXECUTOR_INTERRUPTED%'));
 if n<>1 then raise exception 'expected exactly one B1 typed constraint'; end if;
 execute format('alter table tenant_runtime.operation_events drop constraint %I',old_name);
end $$;
alter table tenant_runtime.operation_events add constraint operation_events_typed_code_v2 check(code in ('NONE','DISPATCHING','DISPATCH_CLAIMED','OBSERVING','PROVIDER_REJECTED','EFFECT_UNKNOWN','OBSERVATION_CONFIRMED','PRECONDITION_FAILED','EXECUTOR_INTERRUPTED'));
commit;
