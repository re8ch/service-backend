insert into bifurcate.tool_publications(publication_ref,owner_org_ref,slug,display_name,lifecycle,created_by_subject)
values ('toolpub_demo0001','publisher','demo','Demo','published',gen_random_uuid());

with spec as (select '{
  "toolRef":"tool://publisher/demo",
  "providerAudience":"https://demo.service.re8ch.com",
  "allowedScopes":["demo.read","demo.write"],
  "openapi":{"openapi":"3.1.0","servers":[{"url":"https://demo.service.re8ch.com"}],
    "paths":{"/v1/check":{"post":{"operationId":"demo_check","summary":"Run a check","x-re8ch-scopes":["demo.read"],
       "requestBody":{"content":{"application/json":{"schema":{"type":"object","additionalProperties":false,"required":["value"],"properties":{"value":{"type":"string"}}}}}},
       "responses":{"200":{"description":"OK"}}}}}}
}'::jsonb as doc)
insert into bifurcate.tool_revisions(revision_ref,publication_ref,revision_number,definition,definition_sha256,lifecycle,created_by_subject)
select 'toolrev_'||repeat('1',32),'toolpub_demo0001',1,doc,encode(sha256(convert_to(doc::text,'UTF8')),'hex'),'published',gen_random_uuid() from spec;
insert into bifurcate.tool_audiences(audience_ref,publication_ref,target_org_ref,audience_kind,state,requested_by_subject,approved_by_subject,approved_at)
values ('toolaud_'||repeat('2',32),'toolpub_demo0001','acme','organization','active',gen_random_uuid(),gen_random_uuid(),now());
insert into bifurcate.tool_installations(installation_ref,audience_ref,publication_ref,installed_org_ref,revision_ref,state,installed_by_subject,installed_at)
values ('toolins_'||repeat('3',32),'toolaud_'||repeat('2',32),'toolpub_demo0001','acme','toolrev_'||repeat('1',32),'installed',gen_random_uuid(),now());
insert into bifurcate.tool_bindings(binding_ref,installation_ref,owner_org_ref,service_instance_ref,service_binding_ref,provider_kind,state,ready_at)
values ('toolbind_'||repeat('4',32),'toolins_'||repeat('3',32),'acme','instance://demo','binding://demo','openapi','ready',now());
