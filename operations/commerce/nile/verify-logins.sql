-- Run as the sandbox DBA after login binding and before enabling a workload.
begin read only;
do $$
declare
  name text;
  login text;
begin
  if current_database() <> 'commerce_nile_test' then raise exception 'unexpected database'; end if;
  foreach name in array array['nile_api', 'nile_signer', 'nile_worker'] loop
    login := name || '_login';
    if not exists (select from pg_roles where rolname = login and rolcanlogin and rolinherit
                   and not (rolsuper or rolcreatedb or rolcreaterole or rolreplication or rolbypassrls))
       or not pg_has_role(login, name, 'USAGE')
       or exists (select from pg_roles where rolname not in (login, name)
                  and pg_has_role(login, oid, 'MEMBER'))
       or not has_database_privilege(login, current_database(), 'CONNECT')
       or has_database_privilege(login, current_database(), 'CREATE,TEMPORARY')
       or has_schema_privilege(login, 'nile', 'CREATE')
       or has_schema_privilege(login, 'public', 'CREATE')
       or has_table_privilege(login, 'nile.transfers', 'INSERT,DELETE,TRUNCATE')
       or has_any_column_privilege(login, 'nile.transfers', 'SELECT') <> (name <> 'nile_api')
       or has_table_privilege(login, 'nile.status', 'SELECT') <> (name = 'nile_api')
       or has_function_privilege(login, 'nile.approve(uuid,uuid)', 'EXECUTE') <> (name = 'nile_api')
       or has_function_privilege(login, 'nile.claim(uuid)', 'EXECUTE') <> (name = 'nile_signer')
       or has_function_privilege(login, 'nile.settle(uuid,text,timestamptz,text,text,text,bigint)', 'EXECUTE') <> (name = 'nile_worker')
       or exists (select from pg_attribute where attrelid='nile.transfers'::regclass
                  and attnum>0 and not attisdropped and
                  has_column_privilege(login, attrelid, attname, 'UPDATE') <>
                    ((name='nile_signer' and attname in ('signed_tx','txid'))
                      or (name='nile_worker' and attname in ('attempted_at','broadcast_at','review'))))
       or exists (select from pg_class c join pg_namespace n on c.relnamespace=n.oid
                  where n.nspname in ('billing','commerce') and c.relkind in ('r','p')
                  and has_any_column_privilege(login,c.oid,'INSERT,UPDATE,SELECT')) then
      raise exception 'unexpected authority for %', login;
    end if;
  end loop;
end $$;
commit;
