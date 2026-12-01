-- Native metadata publication only; this never installs a provider or asserts Ready.
begin transaction isolation level serializable;
set local role re8ch_billing_migrator;
create extension if not exists pgcrypto with schema public;
create table if not exists bifurcate.tool_publication_operations (
  owner_org_ref text not null,
  idempotency_key text not null check (length(idempotency_key) between 16 and 128),
  actor_subject uuid not null,
  plan_hash text not null check (plan_hash ~ '^[a-f0-9]{64}$'),
  receipt jsonb not null,
  created_at timestamptz not null default now(),
  primary key(owner_org_ref,idempotency_key)
);
revoke all on bifurcate.tool_publication_operations from public;

create or replace function bifurcate_api.plan_apply_tool_publication(
  p_action text,p_verified_subject uuid,p_active_org_ref text,p_definition jsonb,
  p_expected_version bigint,p_plan_hash text default '',p_idempotency_key text default '')
returns jsonb language plpgsql security definer
set search_path=pg_catalog,pg_temp
as $$
declare
  publication text;
  revision text;
  actual_version bigint;
  definition_hash text;
  plan_hash text;
  receipt jsonb;
  operation bifurcate.tool_publication_operations%rowtype;
  lifecycle text;
begin
  if p_action is null or p_action not in ('plan','apply') or p_verified_subject is null
     or p_verified_subject='00000000-0000-0000-0000-000000000000'::uuid
     or p_active_org_ref is null or p_active_org_ref='admin'
     or p_active_org_ref !~ '^[a-z0-9][a-z0-9_-]{0,127}$'
     or p_expected_version is null or p_expected_version<0
     or jsonb_typeof(p_definition) is distinct from 'object'
     then raise exception 'invalid publication request'; end if;
  -- One reviewed provider contract; additional audiences/providers need their owner review.
  if p_definition - array['toolRef','providerAudience','allowedScopes','sourceRevision','artifactDigest'] <> '{}'::jsonb
     or not p_definition ?& array['toolRef','providerAudience','allowedScopes','sourceRevision','artifactDigest']
     or p_definition->>'toolRef' is distinct from 'tool://8iops/stalwart-agent-tools'
     or p_definition->>'providerAudience' is distinct from 're8ch-tenant-tool'
     or (p_definition->>'sourceRevision' ~ '^git:[a-f0-9]{40}$') is not true
     or (p_definition->>'artifactDigest' ~ '^sha256:[a-f0-9]{64}$') is not true
     or jsonb_typeof(p_definition->'allowedScopes') is distinct from 'array'
     then raise exception 'publication is outside reviewed provider contract'; end if;
  if jsonb_array_length(p_definition->'allowedScopes') not between 1 and 6
     or not '["mail.read","mail.send","calendar.read","calendar.respond","contacts.read","files.read"]'::jsonb @> (p_definition->'allowedScopes')
     or (select count(distinct s) from jsonb_array_elements(p_definition->'allowedScopes') s) <> jsonb_array_length(p_definition->'allowedScopes')
     then raise exception 'invalid publication scopes'; end if;
  publication := 'toolpub_'||substr(encode(public.digest(convert_to(p_active_org_ref||chr(10)||'stalwart-agent-tools','UTF8'),'sha256'),'hex'),1,32);
  definition_hash := encode(public.digest(convert_to(p_definition::text,'UTF8'),'sha256'),'hex');
  plan_hash := encode(public.digest(convert_to(jsonb_build_object('actor',p_verified_subject,
    'owner',p_active_org_ref,'publication',publication,'definition',p_definition,
    'expectedVersion',p_expected_version)::text,'UTF8'),'sha256'),'hex');
  if p_action='apply' then
    if p_plan_hash is distinct from plan_hash or p_idempotency_key is null
       or length(p_idempotency_key) not between 16 and 128 then raise exception 'exact plan and idempotency key required'; end if;
    perform pg_advisory_xact_lock(hashtextextended('tool-publication:'||p_active_org_ref,0));
    select * into operation from bifurcate.tool_publication_operations o
      where o.owner_org_ref=p_active_org_ref and o.idempotency_key=p_idempotency_key;
    if found then
      if operation.actor_subject<>p_verified_subject or operation.plan_hash<>plan_hash then raise exception 'idempotency conflict'; end if;
      return operation.receipt;
    end if;
  end if;
  select p.lifecycle into lifecycle from bifurcate.tool_publications p where p.publication_ref=publication;
  if found and lifecycle not in ('draft','published') then raise exception 'publication lifecycle disallows update'; end if;
  select coalesce(max(r.revision_number),0) into actual_version from bifurcate.tool_revisions r where r.publication_ref=publication;
  if actual_version<>p_expected_version then raise exception 'publication version conflict'; end if;
  revision := 'toolrev_'||substr(plan_hash,1,32);
  receipt := jsonb_build_object('state',case when p_action='plan' then 'planned' else 'published' end,
    'ownerOrgRef',p_active_org_ref,'publicationRef',publication,'revisionRef',revision,
    'definitionSha256',definition_hash,'planHash',plan_hash,'expectedVersion',p_expected_version,
    'version',p_expected_version+1,'installationState','uninstalled','credentialMaterialReturned',false);
  if p_action='plan' then return receipt; end if;
  insert into bifurcate.tool_publications(publication_ref,owner_org_ref,slug,display_name,lifecycle,created_by_subject)
    values(publication,p_active_org_ref,'stalwart-agent-tools','Stalwart Agent Tools','published',p_verified_subject)
    on conflict(publication_ref) do update set lifecycle='published',updated_at=now()
      where bifurcate.tool_publications.owner_org_ref=p_active_org_ref;
  insert into bifurcate.tool_revisions(revision_ref,publication_ref,revision_number,definition,definition_sha256,lifecycle,created_by_subject)
    values(revision,publication,p_expected_version+1,p_definition,definition_hash,'published',p_verified_subject);
  insert into bifurcate.tool_publication_operations(owner_org_ref,idempotency_key,actor_subject,plan_hash,receipt)
    values(p_active_org_ref,p_idempotency_key,p_verified_subject,plan_hash,receipt);
  return receipt;
end;
$$;
revoke all on function bifurcate_api.plan_apply_tool_publication(text,uuid,text,jsonb,bigint,text,text) from public;
grant execute on function bifurcate_api.plan_apply_tool_publication(text,uuid,text,jsonb,bigint,text,text) to billing_commerce_runtime;
notify pgrst,'reload schema';
commit;
