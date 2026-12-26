-- Apply through the reviewed billing schema migration authority only.
-- Runtime credentials retain DML access and never receive schema DDL privileges.

begin transaction isolation level serializable;

set local role re8ch_billing_migrator;

create table if not exists tenant_runtime.doubao_login_codes (
  token_hash text primary key,
  app_id text not null,
  open_id text not null,
  subject text not null,
  upstream_token text not null,
  scope text not null,
  expires_at bigint not null,
  consumed_at bigint
);
create index if not exists doubao_login_codes_expiry
  on tenant_runtime.doubao_login_codes(expires_at);

create table if not exists tenant_runtime.doubao_mcp_tokens (
  access_hash text primary key,
  refresh_hash text not null unique,
  app_id text not null,
  open_id text not null,
  subject text not null,
  upstream_token text not null,
  scope text not null,
  access_expires_at bigint not null,
  refresh_expires_at bigint not null,
  revoked_at bigint,
  rotated_at bigint,
  created_at bigint not null,
  updated_at bigint not null
);
create index if not exists doubao_mcp_tokens_open_id
  on tenant_runtime.doubao_mcp_tokens(app_id, open_id);
create index if not exists doubao_mcp_tokens_refresh_expiry
  on tenant_runtime.doubao_mcp_tokens(refresh_expires_at);

create table if not exists tenant_runtime.doubao_delete_requests (
  request_id text primary key,
  open_id text not null,
  processed_at bigint not null
);

grant select, insert, update, delete on tenant_runtime.doubao_login_codes to billing_commerce_runtime;
grant select, insert, update, delete on tenant_runtime.doubao_mcp_tokens to billing_commerce_runtime;
grant select, insert, update, delete on tenant_runtime.doubao_delete_requests to billing_commerce_runtime;

commit;
