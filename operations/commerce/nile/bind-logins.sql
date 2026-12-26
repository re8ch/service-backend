-- One-time DBA migration after the reviewed sandbox schema. Use a dedicated
-- PostgreSQL instance. Credentials are installed separately by the secret owner.
begin;
do $$
begin
  if current_database() <> 'commerce_nile_test' or exists (
    select from pg_database
    where not datistemplate and datname not in ('postgres', current_database())
  ) then
    raise exception 'requires a dedicated commerce_nile_test instance';
  end if;
  if (select count(*) from pg_roles
      where rolname in ('nile_api', 'nile_signer', 'nile_worker')
      and not (rolcanlogin or rolsuper or rolcreatedb or rolcreaterole or rolreplication or rolbypassrls)) <> 3
     or exists (select from pg_auth_members m join pg_roles r on r.oid = m.member
                where r.rolname in ('nile_api', 'nile_signer', 'nile_worker')) then
    raise exception 'missing or overprivileged Nile group';
  end if;
end $$;
revoke all on database commerce_nile_test from public;
revoke create on schema public from public;
create role nile_api_login login inherit connection limit 12;
create role nile_signer_login login inherit connection limit 4;
create role nile_worker_login login inherit connection limit 4;
grant nile_api to nile_api_login;
grant nile_signer to nile_signer_login;
grant nile_worker to nile_worker_login;
grant connect on database commerce_nile_test to nile_api_login, nile_signer_login, nile_worker_login;
commit;
