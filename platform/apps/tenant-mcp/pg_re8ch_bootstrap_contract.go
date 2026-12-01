package main

// This read-only catalog contract is fixed to tenant-runtime-state.sql SHA-256
// 2b93741b640404a7d5ac2016e33237272d463862de4ac8100b443a88861ffb9e.
// Base recovery must verify the complete schema before recording completion;
// existence of the schema or ledger alone never proves the migration succeeded.
// Signatures use | because the native backend splits SQL statements on semicolons.
// PostgreSQL 18 also catalogs NOT NULL as contype=n, already checked via attnotnull.
const tenantRuntimeBootstrapContractSQL = `WITH
expected_columns AS (
  SELECT key AS table_name, value AS signature
  FROM jsonb_each_text($columns${
  "dynamic_skills": "ref:text!|tenant:text!|name:text!|version:int4!|description:text!|workflow:text!|status:text!|subject:text!|reviewer:text?|created_at:text!|reviewed_at:text?|owner_subject:text!=''",
  "collaboration_connections": "ref:text!|tenant:text!|subject:text!|request_hash:text!|scopes:text!|state:text!|account_id:text!=''|expires:int8!=0|verification_uri:text!=''|user_code:text!=''|next_poll:int8!=0|poll_interval:int8!=5",
  "collaboration_writes": "tenant:text!|subject:text!|key:text!|request_hash:text!|state:text!|result:text!=''",
  "instances": "resource_ref:text!|tenant_ref:text!|name:text!|service_class:text!|state:text!|spec_json:text!|generation:int8!|created_at:text!|updated_at:text!|deleted_at:text?",
  "operations": "operation_id:text!|tenant_ref:text!|resource_ref:text!|action:text!|idempotency_key:text!|request_hash:text!|before_json:text?|after_json:text?|result_json:text!|created_at:text!",
  "bindings": "binding_ref:text!|tenant_ref:text!|resource_ref:text!|binding_type:text!|binding_json:text!|revoked_at:text?|created_at:text!",
  "received_usage": "event_id:text!|tenant_ref:text!|resource_ref:text!|event_json:text!|received_at:text!",
  "usage_outbox": "event_id:text!|tenant_ref:text!|resource_ref:text!|event_json:text!|delivered_at:text?|created_at:text!",
  "cluster_registrations": "registration_ref:text!|tenant_ref:text!|cluster_uid:text!|region_ref:text!|issuer:text!|public_key_hash:text!|capabilities_json:text!|state:text!|enrollment_ref:text!|created_at:text!|updated_at:text!",
  "cluster_connections": "connection_ref:text!|registration_ref:text!|tenant_ref:text!|state:text!|identity_ref:text!|last_heartbeat:text?|revoked_at:text?|created_at:text!",
  "admin_database_operations": "organization_ref:text!|idempotency_key:text!|request_hash:text!|state:text!|result_json:text?|created_at:text!|updated_at:text!",
  "mcp_catalog_revisions": "revision:text!|tenant_ref:text!|service_name:text!|definition_json:text!|state:text!|previous_revision:text?|operation_key:text!|actor:text!|created_at:text!",
  "tool_registrations": "registration_ref:text!|revision:text!|tenant_ref:text!|service_name:text!|tool_name:text!|input_schema_json:text!|tool_definition_json:text!|schema_sha256:text!|definition_sha256:text!|created_at:text!",
  "mcp_catalog_heads": "tenant_ref:text!|service_name:text!|revision:text!",
  "mcp_catalog_outbox": "sequence:int8!@a|event_id:text!|tenant_ref:text!|service_name:text!|revision:text!|event_json:text!|created_at:text!",
  "credential_redemptions": "token_hash:text!|credential_ref:text!|tenant:text!|expires_at:int8!|consumed_at:int8?",
  "credential_adoptions": "token_hash:text!|tenant:text!|expires_at:int8!|consumed_at:int8?"
}$columns$::jsonb)
),
expected_constraints AS (
  SELECT value AS signature FROM jsonb_array_elements_text($constraints$[
  "dynamic_skills/p:ref",
  "dynamic_skills/u:tenant,name,version",
  "dynamic_skills/c:status=ANYARRAY['Pending','Published','Revoked']",
  "collaboration_connections/p:ref",
  "collaboration_writes/p:tenant,subject,key",
  "instances/p:resource_ref",
  "instances/u:tenant_ref,name",
  "operations/p:operation_id",
  "operations/u:tenant_ref,idempotency_key",
  "bindings/p:binding_ref",
  "received_usage/p:event_id",
  "usage_outbox/p:event_id",
  "cluster_registrations/p:registration_ref",
  "cluster_registrations/u:tenant_ref,cluster_uid",
  "cluster_connections/p:connection_ref",
  "cluster_connections/u:registration_ref",
  "admin_database_operations/p:organization_ref,idempotency_key",
  "admin_database_operations/c:state=ANYARRAY['pending','completed']",
  "mcp_catalog_revisions/p:revision",
  "mcp_catalog_revisions/u:tenant_ref,operation_key",
  "mcp_catalog_revisions/c:state=ANYARRAY['active','paused']",
  "tool_registrations/p:registration_ref",
  "tool_registrations/u:revision,tool_name",
  "tool_registrations/c:registration_ref~'^toolreg_[a-f0-9]{32}$'",
  "tool_registrations/c:tool_name~'^[a-z][a-z0-9_]{0,127}$'",
  "tool_registrations/c:schema_sha256~'^[a-f0-9]{64}$'",
  "tool_registrations/c:definition_sha256~'^[a-f0-9]{64}$'",
  "tool_registrations/f:revision,tenant_ref,service_name->mcp_catalog_revisions:revision,tenant_ref,service_name:s:a:a",
  "mcp_catalog_heads/p:tenant_ref,service_name",
  "mcp_catalog_heads/f:revision->mcp_catalog_revisions:revision:s:a:a",
  "mcp_catalog_outbox/p:sequence",
  "mcp_catalog_outbox/u:event_id",
  "credential_redemptions/p:token_hash",
  "credential_adoptions/p:token_hash"
]$constraints$::jsonb)
),
expected_indexes AS (
  SELECT * FROM jsonb_to_recordset($indexes$[
  {
    "name": "dynamic_skills_visible",
    "table_name": "dynamic_skills",
    "columns": "tenant,status,name,version",
    "unique": false
  },
  {
    "name": "collaboration_owner",
    "table_name": "collaboration_connections",
    "columns": "tenant,subject",
    "unique": false
  },
  {
    "name": "received_usage_tenant_resource",
    "table_name": "received_usage",
    "columns": "tenant_ref,resource_ref",
    "unique": false
  },
  {
    "name": "received_usage_tenant_received",
    "table_name": "received_usage",
    "columns": "tenant_ref,received_at",
    "unique": false
  },
  {
    "name": "usage_outbox_tenant_resource",
    "table_name": "usage_outbox",
    "columns": "tenant_ref,resource_ref",
    "unique": false
  },
  {
    "name": "mcp_catalog_current",
    "table_name": "mcp_catalog_revisions",
    "columns": "tenant_ref,service_name,created_at",
    "unique": false
  },
  {
    "name": "mcp_catalog_revision_owner",
    "table_name": "mcp_catalog_revisions",
    "columns": "revision,tenant_ref,service_name",
    "unique": true
  },
  {
    "name": "tool_registrations_catalog_lookup",
    "table_name": "tool_registrations",
    "columns": "tenant_ref,service_name,tool_name,revision",
    "unique": false
  },
  {
    "name": "mcp_catalog_outbox_tenant_sequence",
    "table_name": "mcp_catalog_outbox",
    "columns": "tenant_ref,sequence",
    "unique": false
  }
]$indexes$::jsonb)
    AS i(name text, table_name text, columns text, "unique" boolean)
),
roles AS (
  SELECT
    (SELECT oid FROM pg_roles WHERE rolname='re8ch_billing_owner' AND NOT rolcanlogin AND NOT rolsuper) AS owner_oid,
    (SELECT oid FROM pg_roles WHERE rolname='re8ch_billing_migrator' AND NOT rolcanlogin AND NOT rolsuper) AS migrator_oid,
    (SELECT oid FROM pg_roles WHERE rolname='billing_commerce_runtime' AND NOT rolcanlogin AND NOT rolsuper) AS runtime_oid
),
runtime_schema AS (
  SELECT oid, nspowner, nspacl FROM pg_namespace WHERE nspname='tenant_runtime'
),
runtime_tables AS (
  SELECT c.* FROM pg_class c JOIN runtime_schema n ON n.oid=c.relnamespace
  JOIN expected_columns e ON e.table_name=c.relname WHERE c.relkind='r'
),
actual_columns AS (
  SELECT t.relname AS table_name, string_agg(
    a.attname||':'||ty.typname||CASE WHEN a.attnotnull THEN '!' ELSE '?' END||
    CASE WHEN d.oid IS NULL THEN '' ELSE '='||
      regexp_replace(pg_get_expr(d.adbin,d.adrelid),'::text|::bigint|::integer|[()]','','g') END||
    CASE WHEN a.attidentity='a' THEN '@a' WHEN a.attidentity='' THEN '' ELSE '@'||a.attidentity::text END,
    '|' ORDER BY a.attnum) AS signature
  FROM runtime_tables t JOIN pg_attribute a ON a.attrelid=t.oid
  JOIN pg_type ty ON ty.oid=a.atttypid
  LEFT JOIN pg_attrdef d ON d.adrelid=t.oid AND d.adnum=a.attnum
  WHERE a.attnum>0 AND NOT a.attisdropped GROUP BY t.relname
),
actual_constraints AS (
  SELECT t.relname||'/'||c.contype::text||':'||CASE c.contype
    WHEN 'c' THEN translate(regexp_replace(pg_get_expr(c.conbin,c.conrelid),'::text|\s','','g'),'()','')
    ELSE coalesce((SELECT string_agg(a.attname,',' ORDER BY k.ordinality)
      FROM unnest(c.conkey) WITH ORDINALITY k(attnum,ordinality)
      JOIN pg_attribute a ON a.attrelid=c.conrelid AND a.attnum=k.attnum),'') END||
    CASE WHEN c.contype='f' THEN '->'||ref.relname||':'||
      (SELECT string_agg(a.attname,',' ORDER BY k.ordinality)
       FROM unnest(c.confkey) WITH ORDINALITY k(attnum,ordinality)
       JOIN pg_attribute a ON a.attrelid=c.confrelid AND a.attnum=k.attnum)||
       ':'||c.confmatchtype::text||':'||c.confupdtype::text||':'||c.confdeltype::text ELSE '' END||
    CASE WHEN c.convalidated AND NOT c.condeferrable AND NOT c.condeferred THEN '' ELSE ':invalid-flags' END AS signature
  FROM runtime_tables t JOIN pg_constraint c ON c.conrelid=t.oid
  LEFT JOIN pg_class ref ON ref.oid=c.confrelid
  WHERE c.contype<>'n'
),
actual_indexes AS (
  SELECT ix.relname AS name,t.relname AS table_name,
    (SELECT string_agg(a.attname,',' ORDER BY k.ordinality)
      FROM unnest(i.indkey) WITH ORDINALITY k(attnum,ordinality)
      JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.attnum) AS columns,
    i.indisunique AS "unique",
    i.indisvalid AND i.indisready AND i.indpred IS NULL AND i.indexprs IS NULL
      AND i.indnatts=i.indnkeyatts AND am.amname='btree'
      AND NOT EXISTS (SELECT 1 FROM unnest(i.indoption) o WHERE o<>0)
      AND NOT EXISTS (SELECT 1 FROM unnest(i.indclass) o JOIN pg_opclass oc ON oc.oid=o WHERE NOT oc.opcdefault)
      AS valid
  FROM runtime_tables t JOIN pg_index i ON i.indrelid=t.oid
  JOIN pg_class ix ON ix.oid=i.indexrelid JOIN pg_am am ON am.oid=ix.relam
),
actual_policies AS (
  SELECT p.polname, p.polcmd, p.polroles, p.polpermissive,
    pg_get_expr(p.polqual,p.polrelid) AS using_expr,
    pg_get_expr(p.polwithcheck,p.polrelid) AS check_expr
  FROM pg_policy p JOIN runtime_tables t ON t.oid=p.polrelid
  WHERE t.relname='tool_registrations'
),
missing AS (
  SELECT 'database' AS reason WHERE current_database()<>'re8ch_billing'
  UNION ALL SELECT 'roles' FROM roles WHERE owner_oid IS NULL OR migrator_oid IS NULL OR runtime_oid IS NULL
  UNION ALL SELECT 'schema-owner' WHERE NOT EXISTS (
    SELECT 1 FROM runtime_schema n CROSS JOIN roles r WHERE n.nspowner=r.owner_oid)
  UNION ALL SELECT 'schema-public-acl' WHERE EXISTS (
    SELECT 1 FROM runtime_schema n,
      LATERAL aclexplode(coalesce(n.nspacl,acldefault('n',n.nspowner))) acl
    WHERE acl.grantee=0)
  UNION ALL SELECT 'schema-runtime-usage' WHERE NOT EXISTS (
    SELECT 1 FROM runtime_schema n CROSS JOIN roles r WHERE has_schema_privilege(r.runtime_oid,n.oid,'USAGE'))
  UNION ALL SELECT 'columns:'||e.table_name FROM expected_columns e
    LEFT JOIN actual_columns a USING(table_name) WHERE a.signature IS DISTINCT FROM e.signature
  UNION ALL SELECT 'missing-constraint:'||signature FROM (
    SELECT signature FROM expected_constraints EXCEPT SELECT signature FROM actual_constraints) d
  UNION ALL SELECT 'unexpected-constraint:'||signature FROM (
    SELECT signature FROM actual_constraints EXCEPT SELECT signature FROM expected_constraints) d
  UNION ALL SELECT 'constraint-count' WHERE
    (SELECT count(*) FROM actual_constraints)<>(SELECT count(*) FROM expected_constraints)
  UNION ALL SELECT 'index:'||e.name FROM expected_indexes e LEFT JOIN actual_indexes a USING(name)
    WHERE a.table_name IS DISTINCT FROM e.table_name OR a.columns IS DISTINCT FROM e.columns
      OR a."unique" IS DISTINCT FROM e."unique" OR a.valid IS DISTINCT FROM true
  UNION ALL SELECT 'runtime-grants:'||t.relname FROM runtime_tables t CROSS JOIN roles r
    WHERE NOT coalesce(has_table_privilege(r.runtime_oid,t.oid,'SELECT'),false)
       OR NOT coalesce(has_table_privilege(r.runtime_oid,t.oid,'INSERT'),false)
       OR has_table_privilege(r.runtime_oid,t.oid,'UPDATE') IS DISTINCT FROM (t.relname<>'tool_registrations')
       OR has_table_privilege(r.runtime_oid,t.oid,'DELETE') IS DISTINCT FROM (t.relname<>'tool_registrations')
  UNION ALL SELECT 'identity-sequence-grants' WHERE NOT EXISTS (
    SELECT 1 FROM pg_class seq JOIN runtime_schema n ON n.oid=seq.relnamespace CROSS JOIN roles r
    WHERE seq.relname='mcp_catalog_outbox_sequence_seq' AND seq.relkind='S'
      AND has_sequence_privilege(r.runtime_oid,seq.oid,'USAGE')
      AND has_sequence_privilege(r.runtime_oid,seq.oid,'SELECT'))
  UNION ALL SELECT 'rls:'||t.relname FROM runtime_tables t
    WHERE t.relrowsecurity IS DISTINCT FROM (t.relname='tool_registrations') OR t.relforcerowsecurity
  UNION ALL SELECT 'read-policy' WHERE NOT EXISTS (
    SELECT 1 FROM actual_policies p CROSS JOIN roles r
    WHERE p.polname='tool_registrations_runtime_read' AND p.polcmd='r' AND p.polpermissive
      AND p.polroles=ARRAY[r.runtime_oid] AND p.using_expr='true' AND p.check_expr IS NULL)
  UNION ALL SELECT 'insert-policy' WHERE NOT EXISTS (
    SELECT 1 FROM actual_policies p CROSS JOIN roles r
    WHERE p.polname='tool_registrations_runtime_insert' AND p.polcmd='a' AND p.polpermissive
      AND p.polroles=ARRAY[r.runtime_oid] AND p.using_expr IS NULL AND p.check_expr='true')
  UNION ALL SELECT 'policy-count' WHERE (SELECT count(*) FROM actual_policies)<>2
)
`

const tenantRuntimeBootstrapVerificationSQL = tenantRuntimeBootstrapContractSQL + `SELECT CASE WHEN EXISTS (SELECT 1 FROM missing) THEN 'mismatch' ELSE 'verified' END AS verification`

const tenantRuntimeBootstrapMismatchSQL = tenantRuntimeBootstrapContractSQL + `SELECT reason FROM missing ORDER BY reason`
