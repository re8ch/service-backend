-- Apply after tool-publication-authority.sql in re8ch_billing.
begin;
set local role re8ch_billing_migrator;

-- Only a trusted publisher can expose an operation. The immutable revision
-- owns the document; a binding never supplies its own URL or credential.
create table if not exists bifurcate.openapi_operations (
  binding_ref text not null references bifurcate.tool_bindings,
  revision_ref text not null references bifurcate.tool_revisions,
  operation_id text not null check (operation_id ~ '^[a-z][a-z0-9_]{0,58}$'),
  method text not null check (method in ('get','post')),
  path text not null check (path ~ '^(/[a-zA-Z0-9_-]+)+$'),
  primary key (binding_ref,revision_ref,operation_id),
  unique (binding_ref,revision_ref,method,path)
);

create or replace function bifurcate_api.active_openapi_operations(org text)
returns table (binding_ref text, revision_ref text, owner_org_ref text, tool_ref text,
  audience text, scopes jsonb, operation_id text, method text, path text,
  description text, input_schema jsonb, definition_sha256 text)
language sql stable security definer set search_path=pg_catalog,pg_temp as $$
  with candidates as (
    select b.binding_ref,b.revision_ref,b.owner_org_ref,b.tool_ref,b.provider_audience,
      b.allowed_scopes,o.operation_id,o.method,o.path,r.definition_sha256,
      r.definition->'openapi' doc
    from bifurcate.ready_tool_bindings b
    join bifurcate.openapi_operations o using(binding_ref,revision_ref)
    join bifurcate.tool_revisions r using(revision_ref)
    where b.active_org_ref=org and b.provider_kind='openapi'
  ), ops as (
    select *, doc->'paths'->path->method op, count(*) over(partition by operation_id) copies
    from candidates
  )
  select binding_ref,revision_ref,owner_org_ref,tool_ref,provider_audience,op->'x-re8ch-scopes',
    operation_id,method,path,coalesce(op->>'summary',operation_id),
    case when method='get' then '{"type":"object","additionalProperties":false}'::jsonb
      else op #> '{requestBody,content,application/json,schema}' end, definition_sha256
  from ops where copies=1 and doc->>'openapi' like '3.1.%'
    and doc->'servers'=jsonb_build_array(jsonb_build_object('url',provider_audience))
    and provider_audience ~ '^https://(api|[a-z0-9][a-z0-9-]*[.]service)[.]re8ch[.]com$'
    and op->>'operationId'=operation_id
    and jsonb_typeof(op->'x-re8ch-scopes')='array'
    and op->'x-re8ch-scopes' <> '[]'::jsonb
    and allowed_scopes @> (op->'x-re8ch-scopes')
    and not (op ?| array['parameters','servers','$ref'])
    and not ((doc->'paths'->path) ?| array['parameters','servers','$ref'])
    and ((method='get' and not op ? 'requestBody') or
      (method='post' and op #>> '{requestBody,content,application/json,schema,type}'='object'))
  order by operation_id;
$$;

create or replace function bifurcate_api.set_openapi_operation(
  binding text, revision text, operation text, verb text, route text, enabled boolean)
returns void language plpgsql security invoker set search_path=pg_catalog,pg_temp as $$
declare org text;
begin
  select owner_org_ref into strict org from bifurcate.tool_bindings where binding_ref=binding for update;
  if enabled is true then
    insert into bifurcate.openapi_operations values(binding,revision,operation,verb,route)
      on conflict (binding_ref,revision_ref,operation_id) do nothing;
    if not exists (select from bifurcate_api.active_openapi_operations(org)
      where binding_ref=binding and revision_ref=revision and operation_id=operation and method=verb and path=route)
    then raise exception 'operation not eligible or ambiguous'; end if;
  elsif enabled is false then
    delete from bifurcate.openapi_operations where binding_ref=binding and revision_ref=revision
      and operation_id=operation and method=verb and path=route;
  else raise exception 'activation decision required';
  end if;
  perform pg_notify('re8ch_mcp_catalog',encode(sha256(convert_to(org,'UTF8')),'hex'));
end $$;
revoke all on bifurcate.openapi_operations from public;
revoke all on function bifurcate_api.set_openapi_operation(text,text,text,text,text,boolean) from public;
revoke all on function bifurcate_api.active_openapi_operations(text) from public;
grant execute on function bifurcate_api.active_openapi_operations(text) to billing_commerce_runtime;
commit;
