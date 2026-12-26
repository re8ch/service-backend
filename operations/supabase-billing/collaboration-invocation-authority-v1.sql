-- Apply after tool-publication-authority and collaboration workload/provider migrations.
begin transaction isolation level serializable;
set local role re8ch_billing_migrator;

-- Only the internal issuer supplies the GoTrue-verified subject and active context.
-- Provider owner/audience remain authoritative published/installed/ready metadata.
create or replace function bifurcate_api.resolve_collaboration_invocation(
  p_binding_ref text, p_active_org_ref text, p_verified_subject uuid,
  p_tool_ref text, p_requested_scopes jsonb)
returns table(binding_ref text, tool_ref text, active_org_ref text, owner_org_ref text,
              provider_audience text, allowed_scopes jsonb, max_ttl_seconds integer)
language plpgsql security definer stable
set search_path = pg_catalog, pg_temp
as $$
declare
  connection tenant_runtime.collaboration_connections%rowtype;
  connection_scopes jsonb;
  provider record;
  providers integer;
begin
  if p_binding_ref is null or p_active_org_ref is null or p_tool_ref is null
     or p_verified_subject is null or p_verified_subject = '00000000-0000-0000-0000-000000000000'::uuid
     or p_binding_ref !~ '^collaboration://[a-f0-9]{32}$'
     or p_active_org_ref !~ '^[a-z0-9][a-z0-9_-]{0,127}$'
     or p_tool_ref !~ '^[a-z][a-z0-9+.-]*://[^[:space:]]+$'
     or length(p_tool_ref) > 512
     or jsonb_typeof(p_requested_scopes) is distinct from 'array' then return; end if;
  if jsonb_array_length(p_requested_scopes) not between 1 and 16
     or exists (select from jsonb_array_elements(p_requested_scopes) s
                where jsonb_typeof(s) <> 'string' or s #>> '{}' !~ '^[a-z][a-z0-9:._/-]{0,127}$')
     or (select count(distinct s) from jsonb_array_elements(p_requested_scopes) s) <> jsonb_array_length(p_requested_scopes)
     then return; end if;
  select c.* into connection from tenant_runtime.collaboration_connections c
   where c.ref=p_binding_ref and c.tenant=p_active_org_ref
     and (c.subject=p_verified_subject::text or c.workload_subject=p_verified_subject::text)
     and c.state='Ready' and c.expires > extract(epoch from statement_timestamp())
     and c.provider_credential_ref ~ ('^credential://stalwart/' || p_active_org_ref || '/[a-f0-9]{32}$');
  if not found then return; end if;
  begin connection_scopes := connection.scopes::jsonb;
  exception when invalid_text_representation then return; end;
  if jsonb_typeof(connection_scopes) is distinct from 'array' then return; end if;
  if not connection_scopes @> p_requested_scopes then return; end if;

  for provider in
    select distinct b.publication_ref,b.revision_ref,b.tool_ref,b.owner_org_ref,
                    b.provider_audience,b.allowed_scopes
      from bifurcate.ready_tool_bindings b
     where b.active_org_ref=p_active_org_ref and b.tool_ref=p_tool_ref
       and b.provider_kind='stalwart'
  loop
    providers := coalesce(providers,0)+1;
    if providers > 1 then return; end if;
    binding_ref := p_binding_ref; tool_ref := provider.tool_ref;
    active_org_ref := p_active_org_ref; owner_org_ref := provider.owner_org_ref;
    provider_audience := provider.provider_audience;
    allowed_scopes := provider.allowed_scopes;
  end loop;
  if providers is distinct from 1 or provider_audience is null or owner_org_ref is null or length(provider_audience) not between 1 and 512
     or owner_org_ref !~ '^[a-z0-9][a-z0-9_-]{0,127}$'
     or jsonb_typeof(allowed_scopes) is distinct from 'array' then return; end if;
  if not allowed_scopes @> p_requested_scopes then return; end if;
  -- Invocation validity cannot outlive the exact collaboration connection.
  max_ttl_seconds := least(300, floor(connection.expires-extract(epoch from statement_timestamp())))::integer;
  if max_ttl_seconds < 1 then return; end if;
  allowed_scopes := p_requested_scopes;
  return next;
end;
$$;
revoke all on function bifurcate_api.resolve_collaboration_invocation(text,text,uuid,text,jsonb) from public;
grant execute on function bifurcate_api.resolve_collaboration_invocation(text,text,uuid,text,jsonb) to billing_commerce_runtime;
notify pgrst, 'reload schema';
commit;
