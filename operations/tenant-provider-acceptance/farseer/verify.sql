-- Bind one parameter from database_identity(re8ch, farseer-db, live UID).
-- The provider must require exactly one row with accepted IS TRUE before commit.
WITH target AS (
  SELECT d.oid AS db, d.datdba AS owner, r.oid AS reader, g.oid AS viewer,
         n.oid AS api, f.oid AS rpc
  FROM pg_catalog.pg_database d
  JOIN pg_catalog.pg_roles r ON r.rolname = d.datname || '_gallery_reader'
  JOIN pg_catalog.pg_roles g ON g.rolname = 'farseer_gallery_ro'
  JOIN pg_catalog.pg_namespace n ON n.nspname = 'farseer_api' AND n.nspowner = d.datdba
  JOIN pg_catalog.pg_proc f ON f.pronamespace = n.oid AND f.proowner = d.datdba
  WHERE d.datname = current_database() AND d.datname = %s
    AND d.datname ~ '^t_re8ch_farseer_db_[a-f0-9]{10}$'
    AND pg_get_userbyid(d.datdba) = d.datname || '_owner'
    AND f.oid = to_regprocedure('farseer_api.farseer_gallery_list(text,jsonb)')
    AND r.rolcanlogin AND r.rolconnlimit = 4 AND NOT g.rolcanlogin
)
SELECT
  has_database_privilege(reader, db, 'CONNECT')
  AND has_schema_privilege(viewer, api, 'USAGE')
  AND has_function_privilege(viewer, rpc, 'EXECUTE')
  AND NOT has_function_privilege(reader, rpc, 'EXECUTE')
  AND EXISTS (SELECT FROM pg_catalog.pg_auth_members
              WHERE member = reader AND roleid = viewer AND NOT admin_option)
  AND NOT EXISTS (SELECT FROM pg_catalog.pg_auth_members
                  WHERE member = viewer OR (member = reader AND (roleid <> viewer OR admin_option)))
  AND NOT EXISTS (
    SELECT FROM pg_catalog.pg_roles p WHERE p.oid IN (reader, viewer) AND (
      p.rolsuper OR p.rolcreatedb OR p.rolcreaterole OR p.rolreplication OR p.rolbypassrls OR p.rolinherit
      OR has_database_privilege(p.oid, db, 'CREATE,TEMPORARY')
      OR EXISTS (SELECT FROM pg_catalog.pg_database d WHERE d.datallowconn AND d.oid <> db
                 AND has_database_privilege(p.oid, d.oid, 'CONNECT'))
      OR EXISTS (SELECT FROM pg_catalog.pg_shdepend s WHERE s.refclassid = 'pg_authid'::regclass
                 AND s.refobjid = p.oid AND (s.deptype = 'o' OR s.dbid NOT IN (0, db)))
      OR EXISTS (
        SELECT FROM pg_catalog.pg_namespace n WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
        AND (has_schema_privilege(p.oid, n.oid, 'CREATE')
          OR EXISTS (SELECT FROM pg_catalog.pg_class c WHERE c.relnamespace = n.oid AND (
            (c.relkind IN ('r','p','v','m','f') AND has_any_column_privilege(p.oid, c.oid, 'SELECT,INSERT,UPDATE,REFERENCES'))
            OR (c.relkind IN ('r','p','v','m','f') AND has_table_privilege(p.oid, c.oid, 'DELETE,TRUNCATE,TRIGGER'))
            OR (c.relkind = 'S' AND has_sequence_privilege(p.oid, c.oid, 'USAGE,SELECT,UPDATE'))))
          OR EXISTS (SELECT FROM pg_catalog.pg_proc f WHERE f.pronamespace = n.oid AND f.oid <> rpc
                     AND has_function_privilege(p.oid, f.oid, 'EXECUTE'))))
    )
  ) AS accepted
FROM target;
