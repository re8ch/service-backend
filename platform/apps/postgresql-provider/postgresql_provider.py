#!/usr/bin/env python3
"""Tenant-isolated PostgreSQL provider for the shared Pigsty authority."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import tenant_control_controller as control

LOG = logging.getLogger("postgresql-provider")
PROVIDER_NAME = "re8ch-postgresql-provider"
SERVICE_CLASS = "database.postgresql.shared.v1"
CATALOG_RUNTIME_PROFILE = "mcp-catalog-runtime-v1"
CATALOG_RUNTIME_ROLE = "mcp_catalog_runtime"
# Platform-only, fixed consumers of the same adopted database. No tenant may
# supply a schema, grant list, role or projection destination.
INDEPENDENT_RUNTIME_PROFILES = {
    "catalog-read-adapter": {"profile": "catalog-read-adapter-v1", "role": "mcp_catalog_reader",
                             "key": "CATALOG_DATABASE_URL", "schema": "bifurcate",
                             "table": "active_mcp_catalog", "grants": "SELECT"},
    "runtime-source-broker": {"profile": "runtime-source-broker-v1", "role": "runtime_source_broker",
                              "key": "SOURCE_OPERATION_DATABASE_URL", "schema": "tenant_runtime",
                              "table": "operations", "grants": "SELECT, INSERT, UPDATE"},
}
ADOPTED_RE8CH_AUTHORITY = ("re8ch", "pg-re8ch")
RE8CH_DATABASE_BINDING = ("re8ch-default", "re8ch-commerce-db-credentials", "re8ch_commerce")
# Reviewed (tenant, instance) -> (namespace, Secret) projections. The empty Secret
# and a Role naming only it must exist first; the provider cannot create either.
TENANT_DATABASE_PROJECTIONS = {
    ("re8ch", "bzops-issuer"): ("re8ch-bzops", "bzops-issuer-db"),
    # A login without ownership of the issuer database, whose owner grants it table access.
    ("re8ch", "bzops-issuer-runtime"): ("re8ch-bzops", "bzops-issuer-runtime-db"),
    ("re8ch", "compocv-db"): ("re8ch-compocv", "compocv-db"),
    ("re8ch", "farseer-db"): ("re8ch-farseer", "farseer-db"),
}
NAME_RE = re.compile(r"^[a-z][a-z0-9-]{0,62}$")
EXTENSIONS = {"citext", "pg_trgm", "pgcrypto", "uuid-ossp", "vector"}

CATALOG_RUNTIME_TENANT_AUTHORIZATION_SQL = """
REVOKE ALL ON SCHEMA tenant_runtime FROM mcp_catalog_runtime CASCADE;
REVOKE ALL ON ALL TABLES IN SCHEMA tenant_runtime FROM mcp_catalog_runtime CASCADE;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA tenant_runtime FROM mcp_catalog_runtime CASCADE;
GRANT USAGE ON SCHEMA tenant_runtime TO mcp_catalog_runtime;
GRANT SELECT ON TABLE
  tenant_runtime.admin_database_operations,
  tenant_runtime.bindings,
  tenant_runtime.cluster_connections,
  tenant_runtime.cluster_registrations,
  tenant_runtime.collaboration_connections,
  tenant_runtime.collaboration_writes,
  tenant_runtime.credential_adoptions,
  tenant_runtime.credential_redemptions,
  tenant_runtime.dynamic_skills,
  tenant_runtime.instances,
  tenant_runtime.mcp_catalog_heads,
  tenant_runtime.mcp_catalog_outbox,
  tenant_runtime.mcp_catalog_revisions,
  tenant_runtime.operations,
  tenant_runtime.received_usage,
  tenant_runtime.tool_registrations,
  tenant_runtime.usage_outbox
TO mcp_catalog_runtime;
GRANT INSERT ON TABLE
  tenant_runtime.admin_database_operations,
  tenant_runtime.bindings,
  tenant_runtime.cluster_registrations,
  tenant_runtime.collaboration_connections,
  tenant_runtime.collaboration_writes,
  tenant_runtime.credential_redemptions,
  tenant_runtime.dynamic_skills,
  tenant_runtime.instances,
  tenant_runtime.mcp_catalog_heads,
  tenant_runtime.mcp_catalog_outbox,
  tenant_runtime.mcp_catalog_revisions,
  tenant_runtime.operations,
  tenant_runtime.received_usage,
  tenant_runtime.tool_registrations
TO mcp_catalog_runtime;
GRANT UPDATE ON TABLE
  tenant_runtime.admin_database_operations,
  tenant_runtime.bindings,
  tenant_runtime.cluster_connections,
  tenant_runtime.collaboration_connections,
  tenant_runtime.collaboration_writes,
  tenant_runtime.credential_adoptions,
  tenant_runtime.credential_redemptions,
  tenant_runtime.dynamic_skills,
  tenant_runtime.instances,
  tenant_runtime.mcp_catalog_heads
TO mcp_catalog_runtime;
GRANT DELETE ON TABLE
  tenant_runtime.collaboration_connections,
  tenant_runtime.mcp_catalog_heads
TO mcp_catalog_runtime;
GRANT USAGE, SELECT ON SEQUENCE tenant_runtime.mcp_catalog_outbox_sequence_seq
TO mcp_catalog_runtime;
ALTER POLICY tool_registrations_runtime_read ON tenant_runtime.tool_registrations
  TO billing_commerce_runtime, mcp_catalog_runtime;
ALTER POLICY tool_registrations_runtime_insert ON tenant_runtime.tool_registrations
  TO billing_commerce_runtime, mcp_catalog_runtime;
"""


def _safe(value: str, limit: int) -> str:
    value = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_") or "tenant"
    return value[:limit].rstrip("_")


def database_identity(tenant: str, instance: str, uid: str) -> tuple[str, str]:
    if not NAME_RE.fullmatch(tenant) or not NAME_RE.fullmatch(instance) or not uid:
        raise PermissionError("invalid tenant database identity")
    digest = hashlib.sha256(f"{tenant}\0{instance}\0{uid}".encode()).hexdigest()[:10]
    stem = f"t_{_safe(tenant, 18)}_{_safe(instance, 18)}_{digest}"
    database = stem[:63]
    role = (stem + "_owner")[:63]
    if database in {"postgres", "re8ch_identity", "re8ch_billing", "re8ch"}:
        raise PermissionError("tenant database collides with an Admin authority")
    return database, role


def validate_parameters(parameters: dict[str, Any]) -> dict[str, Any]:
    allowed = {"storageGiB", "connectionClass", "backupClass", "retentionClass", "extensions"}
    if set(parameters) - allowed:
        raise PermissionError("PostgreSQL parameters are not published")
    storage = parameters.get("storageGiB")
    if type(storage) is not int or not 1 <= storage <= 1024:
        raise PermissionError("storageGiB must be between 1 and 1024")
    connection = parameters.get("connectionClass", "standard")
    backup = parameters.get("backupClass", "pigsty-pitr")
    retention = parameters.get("retentionClass", "standard")
    if connection not in {"small", "standard", "large"}:
        raise PermissionError("connectionClass is not published")
    if backup not in {"pigsty-pitr"} or retention not in {"standard", "extended"}:
        raise PermissionError("backup or retention class is not published")
    extensions = parameters.get("extensions", [])
    if not isinstance(extensions, list) or len(extensions) > 16 or any(item not in EXTENSIONS for item in extensions):
        raise PermissionError("one or more PostgreSQL extensions are not published")
    return {"storageGiB": storage, "connectionClass": connection, "backupClass": backup,
            "retentionClass": retention, "extensions": sorted(set(extensions))}


class Pigsty:
    def __init__(self, kube: control.Kubernetes):
        secret = kube.get("secrets", "supabase-pg-re8ch-secrets", "supabase-pg-re8ch", "api/v1")
        data = secret.get("data") or {}
        self.user = base64.b64decode(data["POSTGRES_USER_READ_WRITE"]).decode()
        self.password = base64.b64decode(data["POSTGRES_PASSWORD"]).decode()
        self.host = os.getenv("PIGSTY_PRIMARY_HOST", "pg-re8ch-primary.pigsty-external.svc.cluster.local")
        self.port = os.getenv("PIGSTY_PRIMARY_PORT", "5432")

    def connect(self, database: str):
        import psycopg
        connection = psycopg.connect(host=self.host, port=self.port, user=self.user, password=self.password,
                                     dbname=database, connect_timeout=10, application_name=PROVIDER_NAME)
        connection.autocommit = True
        return connection

    def ensure(self, database: str, role: str, password: str, extensions: list[str]) -> None:
        from psycopg import sql
        with self.connect("postgres") as connection, connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls "
                           "FROM pg_roles WHERE rolname = %s", (role,))
            row = cursor.fetchone()
            if row is None:
                cursor.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
            elif row[0]:
                raise PermissionError("unexpected tenant database role")
            else:
                # Only a superuser may name the SUPERUSER attribute, even to keep
                # it false, so elevated roles are refused instead of altered.
                cursor.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
            # PostgreSQL 16 gives a CREATEROLE creator only the ADMIN option;
            # assigning and later dropping the database needs membership.
            cursor.execute(sql.SQL("GRANT {} TO CURRENT_USER").format(sql.Identifier(role)))
            cursor.execute("SELECT 1 FROM pg_database WHERE datname = %s", (database,))
            if cursor.fetchone() is None:
                cursor.execute(sql.SQL("CREATE DATABASE {} OWNER {}").format(sql.Identifier(database), sql.Identifier(role)))
            cursor.execute(sql.SQL("ALTER DATABASE {} OWNER TO {}").format(sql.Identifier(database), sql.Identifier(role)))
        for extension in extensions:
            with self.connect(database) as connection, connection.cursor() as cursor:
                cursor.execute(sql.SQL("CREATE EXTENSION IF NOT EXISTS {}").format(sql.Identifier(extension)))

    def ensure_service(self, database: str, role: str, password: str) -> None:
        from psycopg import sql
        with self.connect("postgres") as connection, connection.cursor() as cursor:
            cursor.execute("SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls FROM pg_roles WHERE rolname=%s", (role,))
            row = cursor.fetchone()
            if row is None:
                cursor.execute(sql.SQL("CREATE ROLE {} LOGIN NOINHERIT PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
            elif row[0]:
                raise PermissionError("unexpected service role")
            else:
                cursor.execute(sql.SQL("ALTER ROLE {} LOGIN").format(sql.Identifier(role)))
            cursor.execute("SELECT datdba=current_user::regrole FROM pg_database WHERE datname=%s", (database,))
            row = cursor.fetchone()
            if row is None:
                cursor.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(database)))
            elif not row[0]:
                raise PermissionError("unexpected database owner")
            cursor.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(database)))
            cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
                sql.Identifier(database), sql.Identifier(role)))
        with self.connect(database) as connection, connection.cursor() as cursor:
            cursor.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            cursor.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA public TO {}").format(sql.Identifier(role)))

    def personal_usage(self, database: str, role: str) -> int:
        from psycopg import sql
        with self.connect("postgres") as connection, connection.cursor() as cursor:
            cursor.execute(sql.SQL("ALTER ROLE {} CONNECTION LIMIT 4").format(sql.Identifier(role)))
            cursor.execute(sql.SQL("ALTER DATABASE {} CONNECTION LIMIT 4").format(sql.Identifier(database)))
            cursor.execute("SELECT pg_database_size(%s)", (database,))
            return cursor.fetchone()[0]

    def ensure_catalog_runtime(self, role: str, password: str) -> None:
        """Create the one bounded login used by the dynamic Catalog projector."""
        from psycopg import sql
        if role != CATALOG_RUNTIME_ROLE:
            raise PermissionError("Catalog runtime role is fixed")
        with self.connect("re8ch_billing") as connection, connection.transaction(), connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,))
            if cursor.fetchone() is None:
                cursor.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
            # CREATEROLE identities cannot change SUPERUSER attributes, even to
            # their safe false value. New roles already default to all four
            # non-privileged settings; reconcile only attributes this bounded
            # provider owns without requiring a superuser credential.
            cursor.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {} NOINHERIT CONNECTION LIMIT 20")
                           .format(sql.Identifier(role), sql.Literal(password)))
            cursor.execute(sql.SQL("REVOKE ALL ON DATABASE re8ch_billing FROM {} CASCADE").format(sql.Identifier(role)))
            cursor.execute(sql.SQL("REVOKE ALL ON SCHEMA bifurcate, bifurcate_api FROM {} CASCADE").format(sql.Identifier(role)))
            cursor.execute(sql.SQL("REVOKE ALL ON ALL TABLES IN SCHEMA bifurcate FROM {} CASCADE").format(sql.Identifier(role)))
            cursor.execute(sql.SQL("REVOKE ALL ON ALL FUNCTIONS IN SCHEMA bifurcate_api FROM {} CASCADE").format(sql.Identifier(role)))
            cursor.execute(CATALOG_RUNTIME_TENANT_AUTHORIZATION_SQL)
            cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE re8ch_billing TO {}").format(sql.Identifier(role)))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA bifurcate, bifurcate_api TO {}").format(sql.Identifier(role)))
            cursor.execute(sql.SQL("GRANT SELECT ON bifurcate.active_mcp_catalog TO {}").format(sql.Identifier(role)))
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION bifurcate_api.claim_mcp_catalog_projection_events(integer) TO {}")
                           .format(sql.Identifier(role)))
            cursor.execute(sql.SQL("GRANT EXECUTE ON FUNCTION bifurcate_api.ack_mcp_catalog_projection_event(bigint) TO {}")
                           .format(sql.Identifier(role)))

    def verify_database(self, database: str) -> None:
        with self.connect(database) as connection, connection.cursor() as cursor:
            cursor.execute("SELECT current_database()")
            row = cursor.fetchone()
            if row != (database,):
                raise RuntimeError("PostgreSQL authority returned a different database identity")

    def ensure_independent_runtime(self, name: str, password: str) -> None:
        from psycopg import sql
        profile = INDEPENDENT_RUNTIME_PROFILES[name]
        role, marker = profile["role"], PROVIDER_NAME + "/" + profile["profile"]
        with self.connect("re8ch_billing") as connection, connection.transaction(), connection.cursor() as cursor:
            current = self.checked_independent_role(cursor, name)
            if current is None:
                cursor.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {} NOINHERIT CONNECTION LIMIT 4").format(
                    sql.Identifier(role), sql.Literal(password)))
                cursor.execute(sql.SQL("COMMENT ON ROLE {} IS {}").format(sql.Identifier(role), sql.Literal(marker)))
            cursor.execute(sql.SQL("ALTER ROLE {} LOGIN PASSWORD {} NOINHERIT CONNECTION LIMIT 4").format(
                sql.Identifier(role), sql.Literal(password)))
            actual = self.checked_independent_acl(cursor, name)
            cursor.execute(sql.SQL("GRANT CONNECT ON DATABASE re8ch_billing TO {}").format(sql.Identifier(role)))
            cursor.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(sql.Identifier(profile["schema"]), sql.Identifier(role)))
            required = set(profile["grants"].split(", "))
            if not required <= actual['relation']:
                if name == 'catalog-read-adapter':
                    self.grant_catalog_reader(cursor)
                else:
                    cursor.execute(sql.SQL("GRANT " + profile["grants"] + " ON {}.{} TO {}").format(
                        sql.Identifier(profile["schema"]), sql.Identifier(profile["table"]), sql.Identifier(role)))
            actual = self.checked_independent_acl(cursor, name)
            if actual != {'database': {'CONNECT'}, 'schema': {'USAGE'}, 'relation': required}:
                raise PermissionError('independent runtime exact grants were not established')
            # Business-object ACLs enforce this profile. PUBLIC database defaults
            # remain owner-governed; a session can change its read-only default.
            cursor.execute(sql.SQL("ALTER ROLE {} SET default_transaction_read_only TO {}").format(
                sql.Identifier(role), sql.Literal("on" if name == "catalog-read-adapter" else "off")))

    @staticmethod
    def checked_independent_acl(cursor, name: str):
        """Reject foreign ACLs; never sweep objects belonging to another owner."""
        profile = INDEPENDENT_RUNTIME_PROFILES[name]
        relation = profile['schema'] + '.' + profile['table']
        cursor.execute("""WITH target AS (
          SELECT r.oid AS role_oid,d.oid AS db_oid,%s::regnamespace::oid AS schema_oid,
                 %s::regclass::oid AS relation_oid
          FROM pg_roles r CROSS JOIN pg_database d WHERE r.rolname=%s AND d.datname=current_database()
        ) SELECT EXISTS(SELECT FROM pg_shdepend s CROSS JOIN target t
          WHERE s.refclassid='pg_authid'::regclass AND s.refobjid=t.role_oid
            AND s.deptype IN ('a','i') AND NOT (s.objsubid=0 AND (
              (s.dbid=0 AND s.classid='pg_database'::regclass AND s.objid=t.db_oid) OR
              (s.dbid=t.db_oid AND s.classid='pg_namespace'::regclass AND s.objid=t.schema_oid) OR
              (s.dbid=t.db_oid AND s.classid='pg_class'::regclass AND s.objid=t.relation_oid))))""",
                       (profile['schema'], relation, profile['role']))
        if cursor.fetchone()[0]:
            raise PermissionError('independent runtime has an unexpected ACL dependency')
        cursor.execute("""WITH target AS (SELECT oid FROM pg_roles WHERE rolname=%s), entries AS (
          SELECT 'database' AS kind,a.* FROM pg_database d CROSS JOIN LATERAL aclexplode(d.datacl) a
            WHERE d.datname=current_database()
          UNION ALL SELECT 'schema',a.* FROM pg_namespace n CROSS JOIN LATERAL aclexplode(n.nspacl) a
            WHERE n.oid=%s::regnamespace
          UNION ALL SELECT 'relation',a.* FROM pg_class c CROSS JOIN LATERAL aclexplode(c.relacl) a
            WHERE c.oid=%s::regclass
        ) SELECT e.kind,e.privilege_type,e.is_grantable,e.grantor=t.oid
          FROM entries e CROSS JOIN target t WHERE e.grantee=t.oid OR e.grantor=t.oid""",
                       (profile['role'], profile['schema'], relation))
        allowed = {'database': {'CONNECT'}, 'schema': {'USAGE'},
                   'relation': set(profile['grants'].split(', '))}
        actual = {kind: set() for kind in allowed}
        for kind, privilege, grantable, outward in cursor.fetchall():
            if grantable or outward or privilege not in allowed[kind]:
                raise PermissionError('independent runtime direct ACL exceeds its fixed profile')
            actual[kind].add(privilege)
        return actual

    @staticmethod
    def grant_catalog_reader(cursor):
        """Reuse the existing Catalog handoff's transaction-local owner window."""
        cursor.execute("SELECT has_table_privilege(current_user,'bifurcate.active_mcp_catalog',"
                       "'SELECT WITH GRANT OPTION')")
        if cursor.fetchone()[0]:
            cursor.execute('GRANT SELECT ON bifurcate.active_mcp_catalog TO mcp_catalog_reader')
            return
        cursor.execute("SELECT pg_get_userbyid(relowner) FROM pg_class "
                       "WHERE oid='bifurcate.active_mcp_catalog'::regclass")
        if cursor.fetchone() != ('re8ch_catalog_owner',):
            raise PermissionError('Catalog reader target owner differs from the accepted handoff')
        cursor.execute("SELECT oid,rolname,rolcanlogin,rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls "
                       "FROM pg_roles WHERE rolname IN ('re8ch_catalog_owner','re8ch_catalog_migrator')")
        roles = cursor.fetchall()
        if len(roles) != 2 or any(any(row[2:]) for row in roles):
            raise PermissionError('Catalog owner roles differ from the accepted handoff')
        ids = {row[1]: row[0] for row in roles}
        cursor.execute("SELECT current_user::regrole::oid,"
                       "pg_has_role(current_user,'re8ch_catalog_owner','USAGE'),"
                       "pg_has_role(current_user,'re8ch_catalog_owner','SET')")
        executor, inherits, may_set = cursor.fetchone()
        if inherits or may_set:
            raise PermissionError('Catalog executor already has unexpected persistent owner access')
        snapshot_sql = """SELECT roleid,member,grantor,admin_option,inherit_option,set_option
          FROM pg_auth_members WHERE roleid IN ('re8ch_catalog_owner'::regrole,'re8ch_catalog_migrator'::regrole)
            OR member IN ('re8ch_catalog_owner'::regrole,'re8ch_catalog_migrator'::regrole)
          ORDER BY roleid,member,grantor"""
        cursor.execute(snapshot_sql)
        before = cursor.fetchall()
        owner, migrator = ids['re8ch_catalog_owner'], ids['re8ch_catalog_migrator']
        expected = {(owner, executor, 10, True, False, False),
                    (migrator, executor, 10, True, False, False),
                    (owner, migrator, executor, False, True, True)}
        if set(before) != expected:
            raise PermissionError('Catalog administration memberships differ from the accepted handoff')
        cursor.execute('GRANT re8ch_catalog_owner TO CURRENT_USER '
                       'WITH ADMIN FALSE, INHERIT TRUE, SET TRUE GRANTED BY CURRENT_USER')
        cursor.execute('GRANT SELECT ON bifurcate.active_mcp_catalog TO mcp_catalog_reader')
        cursor.execute('REVOKE re8ch_catalog_owner FROM CURRENT_USER GRANTED BY CURRENT_USER RESTRICT')
        cursor.execute(snapshot_sql)
        if cursor.fetchall() != before:
            raise PermissionError('Catalog temporary owner membership was not restored')
        cursor.execute("SELECT pg_has_role(current_user,'re8ch_catalog_owner','USAGE'),"
                       "pg_has_role(current_user,'re8ch_catalog_owner','SET')")
        if cursor.fetchone() != (False, False):
            raise PermissionError('Catalog temporary owner authority survived cleanup')

    @staticmethod
    def checked_independent_role(cursor, name: str):
        profile = INDEPENDENT_RUNTIME_PROFILES[name]
        cursor.execute("SELECT rolsuper,rolcreatedb,rolcreaterole,rolreplication,rolbypassrls,"
                       "shobj_description(oid,'pg_authid'),"
                       "EXISTS(SELECT 1 FROM pg_auth_members WHERE member=pg_roles.oid),"
                       "EXISTS(SELECT 1 FROM pg_shdepend WHERE refclassid='pg_authid'::regclass "
                       "AND refobjid=pg_roles.oid AND deptype='o') "
                       "FROM pg_roles WHERE rolname=%s", (profile["role"],))
        current = cursor.fetchone()
        if current is not None and (any(current[:5]) or current[5] != PROVIDER_NAME + "/" + profile["profile"] or any(current[6:])):
            raise PermissionError("independent runtime role ownership or privilege mismatch")
        return current

    def suspend_independent_runtime(self, name: str) -> None:
        from psycopg import sql
        profile = INDEPENDENT_RUNTIME_PROFILES[name]
        with self.connect("re8ch_billing") as connection, connection.transaction(), connection.cursor() as cursor:
            if self.checked_independent_role(cursor, name) is None:
                raise PermissionError("independent runtime role has not been provisioned")
            cursor.execute(sql.SQL("ALTER ROLE {} NOLOGIN").format(sql.Identifier(profile["role"])))

    def login(self, role: str, enabled: bool) -> None:
        from psycopg import sql
        with self.connect("postgres") as connection, connection.cursor() as cursor:
            cursor.execute(sql.SQL("ALTER ROLE {} " + ("LOGIN" if enabled else "NOLOGIN")).format(sql.Identifier(role)))

    def drop(self, database: str, role: str) -> None:
        from psycopg import sql
        with self.connect("postgres") as connection, connection.cursor() as cursor:
            cursor.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = %s AND pid <> pg_backend_pid()",
                           (database,))
            cursor.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(database)))
            cursor.execute(sql.SQL("DROP ROLE IF EXISTS {}").format(sql.Identifier(role)))


def credential(kube: control.Kubernetes, tenant: str, uid: str, database: str, role: str) -> tuple[str, str]:
    credential_id = hashlib.sha256(f"postgresql\0{tenant}\0{uid}".encode()).hexdigest()[:32]
    name = "postgresql-" + credential_id
    reference = f"credential://postgresql/{tenant}/{credential_id}"
    try:
        current = kube.get("secrets", name, "credential-broker", "api/v1")
        labels = current.get("metadata", {}).get("labels", {})
        if labels.get("credentials.re8ch.com/tenant") != tenant or labels.get("credentials.re8ch.com/provider") != "postgresql":
            raise PermissionError("PostgreSQL credential ownership does not match")
        return reference, base64.b64decode(current["data"]["password"]).decode()
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
    password = secrets.token_urlsafe(36)
    value = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": "credential-broker",
             "labels": {"credentials.re8ch.com/provider": "postgresql", "credentials.re8ch.com/tenant": tenant,
                        "credentials.re8ch.com/database": database, "credentials.re8ch.com/type": "database-owner"}},
             "type": "Opaque", "stringData": {"username": role, "password": password, "database": database,
             "host": "pg-re8ch-primary.pigsty-external.svc.cluster.local", "port": "5432"}}
    try:
        kube.create("secrets", value, "credential-broker", "api/v1")
    except urllib.error.HTTPError as exc:
        if exc.code != 409:
            raise
        return credential(kube, tenant, uid, database, role)
    return reference, password


def project_tenant_credential(kube: control.Kubernetes, tenant: str, name: str, uid: str,
                              database: str, role: str, password: str) -> bool:
    """Fill the reviewed Secret of a tenant workload; report whether it is current."""
    namespace, secret_name = TENANT_DATABASE_PROJECTIONS[(tenant, name)]
    host, port = "pg-re8ch-primary.pigsty-external.svc.cluster.local", "5432"
    values = {"username": role, "password": password, "host": host, "port": port, "database": database,
              "uri": f"postgresql://{role}:{urllib.parse.quote(password, safe='')}@{host}:{port}/{database}"}
    try:
        current = kube.get("secrets", secret_name, namespace, "api/v1")
        labels = current.get("metadata", {}).get("labels") or {}
        if (labels.get("credentials.re8ch.com/provider") != "postgresql"
                or labels.get("credentials.re8ch.com/tenant") != tenant
                or labels.get("credentials.re8ch.com/type") != "tenant-database-projection"):
            raise PermissionError("tenant database projection ownership does not match")
        data = {key: base64.b64encode(value.encode()).decode() for key, value in values.items()}
        if (labels.get("credentials.re8ch.com/instance") != uid
                or any((current.get("data") or {}).get(key) != value for key, value in data.items())):
            kube.patch("secrets", secret_name,
                       {"metadata": {"labels": {"credentials.re8ch.com/instance": uid}}, "stringData": values},
                       namespace, "api/v1")
        return True
    except (PermissionError, urllib.error.HTTPError) as exc:
        # The database itself is healthy; do not mark the instance Failed.
        LOG.warning("database credential projection for %s/%s is pending: %s", tenant, name, exc)
        return False


def catalog_runtime_credential(kube: control.Kubernetes, uid: str, rotation: str) -> tuple[str, str, str]:
    """Prepare Catalog material without publishing it before the database accepts it."""
    name = "postgresql-mcp-catalog-runtime"
    reference = "credential://postgresql/platform/mcp-catalog-runtime"
    try:
        current = kube.get("secrets", name, "credential-broker", "api/v1")
        labels = current.get("metadata", {}).get("labels", {})
        if labels.get("credentials.re8ch.com/tenant") != "platform" or labels.get("credentials.re8ch.com/type") != "catalog-runtime":
            raise PermissionError("Catalog runtime credential ownership does not match")
        password = base64.b64decode(current["data"]["password"]).decode()
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        password = secrets.token_urlsafe(36)
        value = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": name, "namespace": "credential-broker",
                 "labels": {"credentials.re8ch.com/provider": "postgresql", "credentials.re8ch.com/tenant": "platform",
                            "credentials.re8ch.com/database": "re8ch_billing", "credentials.re8ch.com/type": "catalog-runtime"}},
                 "type": "Opaque", "stringData": {"username": "mcp_catalog_runtime", "password": password,
                 "database": "re8ch_billing", "host": "pg-re8ch-primary.pigsty-external.svc.cluster.local", "port": "5432"}}
        try:
            current = kube.create("secrets", value, "credential-broker", "api/v1")
        except urllib.error.HTTPError as create_exc:
            if create_exc.code != 409:
                raise
            return catalog_runtime_credential(kube, uid, rotation)
    labels = current.get("metadata", {}).get("labels", {})
    if labels.get("credentials.re8ch.com/rotation") != rotation:
        password = secrets.token_urlsafe(36)
    # Consumers assemble or project this broker-held URL server-side; it is never returned by MCP/status.
    database_url = (
        "postgresql://mcp_catalog_runtime:" + urllib.parse.quote(password, safe="") +
        "@pg-re8ch-primary.pigsty-external.svc.cluster.local:5432/re8ch_billing"
    )
    return reference, password, database_url


def project_catalog_runtime_credential(kube: control.Kubernetes, reference: str, password: str,
                                       database_url: str, rotation: str) -> None:
    """Publish the broker credential and its one-key runtime projection after DB commit."""
    name = "postgresql-mcp-catalog-runtime"
    kube.patch("secrets", name, {"metadata": {"labels": {"credentials.re8ch.com/type": "catalog-runtime",
                                                            "credentials.re8ch.com/rotation": rotation}},
                                 "stringData": {"password": password,
                                                "MCP_CATALOG_DATABASE_URL": database_url}},
               "credential-broker", "api/v1")
    kube.patch("secrets", "mcp-catalog-database",
               {"metadata": {"labels": {"credentials.re8ch.com/provider": "postgresql",
                                          "credentials.re8ch.com/type": "catalog-runtime-projection",
                                          "credentials.re8ch.com/rotation": rotation}},
                "stringData": {"MCP_CATALOG_DATABASE_URL": database_url}},
               "tenant-infrastructure", "api/v1")


def independent_runtime_credential(kube: control.Kubernetes, name: str, rotation: str) -> tuple[str, str, str]:
    profile = INDEPENDENT_RUNTIME_PROFILES[name]
    secret_name, reference = "postgresql-" + name, "credential://postgresql/platform/" + name
    try:
        current = kube.get("secrets", secret_name, "credential-broker", "api/v1")
        labels = current.get("metadata", {}).get("labels", {})
        if (labels.get("credentials.re8ch.com/provider") != "postgresql"
                or labels.get("credentials.re8ch.com/tenant") != "platform"
                or labels.get("credentials.re8ch.com/type") != profile["profile"]):
            raise PermissionError("independent runtime credential ownership mismatch")
        password = base64.b64decode(current["data"]["password"]).decode()
        if labels.get("credentials.re8ch.com/rotation") != rotation:
            password = secrets.token_urlsafe(36)
    except urllib.error.HTTPError as exc:
        if exc.code != 404:
            raise
        password = secrets.token_urlsafe(36)
        value = {"apiVersion": "v1", "kind": "Secret", "metadata": {"name": secret_name, "namespace": "credential-broker",
                 "labels": {"credentials.re8ch.com/provider": "postgresql", "credentials.re8ch.com/tenant": "platform",
                            "credentials.re8ch.com/type": profile["profile"]}},
                 "type": "Opaque", "stringData": {"username": profile["role"], "password": password}}
        try:
            kube.create("secrets", value, "credential-broker", "api/v1")
        except urllib.error.HTTPError as create_exc:
            if create_exc.code != 409:
                raise
            return independent_runtime_credential(kube, name, rotation)
    database_url = ("postgresql://" + profile["role"] + ":" + urllib.parse.quote(password, safe="")
                    + "@pg-re8ch-primary.pigsty-external.svc.cluster.local:5432/re8ch_billing")
    return reference, password, database_url


def reconcile_independent_runtime(kube: control.Kubernetes, instance: dict[str, Any], pigsty_factory) -> None:
    spec, meta = instance["spec"], instance["metadata"]
    name = meta["name"]
    profile = INDEPENDENT_RUNTIME_PROFILES[name]
    if spec.get("tenantRef") != "platform" or spec.get("parameters") != {"profile": profile["profile"]}:
        raise PermissionError("independent runtime profile is fixed and platform-owned")
    rotation = meta.get("annotations", {}).get("credentials.re8ch.com/rotation")
    if not rotation or len(rotation) > 64:
        raise PermissionError("independent runtime requires a reviewed rotation identifier")
    lifecycle = spec.get("lifecycle")
    if lifecycle not in {"Requested", "Suspended"}:
        raise PermissionError("independent runtime credential may be requested or suspended, not deleted")
    pigsty = pigsty_factory(kube)
    reference = "credential://postgresql/platform/" + name
    access = {"accessRef": reference, "databaseRef": "pigsty://pg-re8ch/re8ch_billing",
              "bindingType": "access:broker-reference", "credentialMaterialReturned": False,
              "privilegeProfile": profile["profile"]}
    if lifecycle == "Suspended":
        pigsty.suspend_independent_runtime(name)
        status(kube, instance, "Suspended", "IndependentRuntimeLoginRevoked", access)
        return
    reference, password, database_url = independent_runtime_credential(kube, name, rotation)
    pigsty.ensure_independent_runtime(name, password)
    # No consumer projection is published until the existing database accepted
    # the role and bounded grants. GitOps precreates this exact empty projection.
    kube.patch("secrets", "postgresql-" + name,
               {"metadata": {"labels": {"credentials.re8ch.com/rotation": rotation}},
                "stringData": {"password": password, profile["key"]: database_url}}, "credential-broker", "api/v1")
    kube.patch("secrets", name + "-database",
               {"metadata": {"labels": {"credentials.re8ch.com/rotation": rotation}},
                "stringData": {profile["key"]: database_url}}, "tenant-infrastructure", "api/v1")
    status(kube, instance, "Ready", "IndependentRuntimeCredentialReady", access)


def status(kube: control.Kubernetes, instance: dict[str, Any], phase: str, reason: str, access: dict[str, Any] | None) -> None:
    meta = instance["metadata"]
    kube.patch_status("tenantserviceinstances", meta["name"], {
        "observedGeneration": meta.get("generation", 1), "phase": phase, "reason": None, "access": access,
        "humanCredentialRef": None, "conditions": [control.condition("Ready", phase == "Ready", reason)],
    }, meta["namespace"])


def project_database_state(kube: control.Kubernetes, namespace: str, name: str, state: str) -> None:
    if state not in {"Ready", "Unavailable"}:
        raise ValueError("invalid database binding state")
    kube.patch("secrets", name, {"metadata": {"annotations": {"re8ch.com/database-state": state}}},
               namespace, "api/v1")


def reconcile(kube: control.Kubernetes, instance: dict[str, Any], pigsty_factory=Pigsty) -> None:
    spec, meta = instance["spec"], instance["metadata"]
    if spec.get("serviceClass") != SERVICE_CLASS:
        return
    tenant, name = spec.get("tenantRef"), meta.get("name")
    if meta.get("labels", {}).get("tenancy.re8ch.com/tenant") != tenant:
        raise PermissionError("service instance tenant label does not match")
    lifecycle = spec.get("lifecycle")
    if name in INDEPENDENT_RUNTIME_PROFILES:
        reconcile_independent_runtime(kube, instance, pigsty_factory)
        return
    if tenant == "platform" and name == "mcp-catalog-runtime":
        if spec.get("parameters") != {"profile": CATALOG_RUNTIME_PROFILE}:
            raise PermissionError("Catalog runtime profile is fixed and accepts no privilege input")
        rotation = meta.get("annotations", {}).get("credentials.re8ch.com/rotation")
        if not rotation or len(rotation) > 64:
            raise PermissionError("Catalog runtime requires a bounded reviewed rotation identifier")
        access_ref, password, database_url = catalog_runtime_credential(kube, meta["uid"], rotation)
        pigsty = pigsty_factory(kube)
        access = {"accessRef": access_ref, "databaseRef": "pigsty://pg-re8ch/re8ch_billing",
                  "bindingType": "access:broker-reference", "credentialMaterialReturned": False,
                  "privilegeProfile": CATALOG_RUNTIME_PROFILE}
        if lifecycle == "Requested":
            pigsty.ensure_catalog_runtime(CATALOG_RUNTIME_ROLE, password)
            project_catalog_runtime_credential(kube, access_ref, password, database_url, rotation)
            status(kube, instance, "Ready", "CatalogRuntimeCredentialReady", access)
        elif lifecycle == "Suspended":
            pigsty.login("mcp_catalog_runtime", False)
            status(kube, instance, "Suspended", "CatalogRuntimeLoginRevoked", access)
        else:
            raise PermissionError("Catalog runtime credential may be requested or suspended, not deleted")
        return
    if (tenant, name) == ADOPTED_RE8CH_AUTHORITY:
        if spec.get("parameters"):
            raise PermissionError("PostgreSQL authority adoption is parameterless")
        if lifecycle != "Requested":
            raise PermissionError("adopted PostgreSQL authorities cannot be suspended or deleted")
        namespace, secret_name, database = RE8CH_DATABASE_BINDING
        try:
            service = kube.get("services", "pg-re8ch-primary", "pigsty-external", "api/v1")
            if not (service.get("spec") or {}).get("clusterIP"):
                raise RuntimeError("PostgreSQL primary service authority is not ready")
            pigsty = pigsty_factory(kube)
            pigsty.verify_database(database)
        except Exception:
            project_database_state(kube, namespace, secret_name, "Unavailable")
            raise
        project_database_state(kube, namespace, secret_name, "Ready")
        # The generic provider reconciler owns the ServiceInstance status and
        # publishes the official Supabase MCP reference. This provider owns
        # only Pigsty/database readiness and never competes for that status.
        return
    if (tenant, name) in {("admin", "pg-identity"), ("admin", "pg-billing")}:
        return
    parameters = validate_parameters(spec.get("parameters") or {})
    personal = bool(control.PERSONAL_OWNER_RE.fullmatch(tenant))
    if personal and lifecycle == "Requested":
        if parameters["storageGiB"] != 1 or parameters["connectionClass"] == "large":
            raise PermissionError("Personal PostgreSQL allows 1 GiB and four connections")
        # Concurrent creates can pass the controller's first list before either exists.
        candidates = [item for item in kube.list("tenantserviceinstances")
                      if item.get("spec", {}).get("tenantRef") == tenant
                      and item["spec"].get("serviceClass") == SERVICE_CLASS
                      and (item.get("status") or {}).get("phase") != "Deleted"]
        first = min(candidates, key=lambda item: (item["metadata"]["creationTimestamp"], item["metadata"]["uid"]))
        if first["metadata"]["uid"] != meta["uid"]:
            raise PermissionError("Personal PostgreSQL permits one active instance")
    database, role = database_identity(tenant, name, meta.get("uid"))
    access_ref, password = credential(kube, tenant, meta["uid"], database, role)
    pigsty = pigsty_factory(kube)
    access = {"accessRef": access_ref, "databaseRef": f"pigsty://pg-re8ch/{database}",
              "bindingType": "access:broker-reference", "credentialMaterialReturned": False,
              "allocatedStorageGiB": parameters["storageGiB"], "backupClass": parameters["backupClass"],
              "retentionClass": parameters["retentionClass"]}
    if lifecycle == "Requested":
        if re.fullmatch(r"db-[0-9a-f]{32}", name):
            if parameters["extensions"]:
                raise PermissionError("service databases do not install extensions")
            pigsty.ensure_service(database, role, password)
        else:
            pigsty.ensure(database, role, password, parameters["extensions"])
        if personal:
            used = pigsty.personal_usage(database, role)
            access.update(usageBytes=used, quotaBytes=1 << 30, connectionLimit=4, quotaExceeded=used >= 1 << 30)
        if (tenant, name) in TENANT_DATABASE_PROJECTIONS:
            access["projectionReady"] = project_tenant_credential(
                kube, tenant, name, meta["uid"], database, role, password)
        status(kube, instance, "Ready", "TenantDatabaseReady", access)
    elif lifecycle == "Suspended":
        pigsty.login(role, False)
        status(kube, instance, "Suspended", "TenantDatabaseLoginRevoked", access)
    elif lifecycle == "Deleting":
        pigsty.drop(database, role)
        status(kube, instance, "Deleted", "TenantDatabaseDeleted", access)
    else:
        raise PermissionError("unsupported PostgreSQL provider lifecycle")


def run_once(kube: control.Kubernetes) -> None:
    for item in kube.list("tenantserviceinstances"):
        if item.get("spec", {}).get("serviceClass") != SERVICE_CLASS:
            continue
        try:
            reconcile(kube, item)
        except Exception as exc:
            LOG.exception("PostgreSQL reconcile failed for %s", item.get("metadata", {}).get("name"))
            meta = item["metadata"]
            if (item.get("spec", {}).get("tenantRef"), meta.get("name")) == ADOPTED_RE8CH_AUTHORITY:
                # The Supabase adapter owns adopted-instance status. Database
                # readiness is already projected on the exact tenant binding.
                continue
            kube.patch_status("tenantserviceinstances", meta["name"], {
                "observedGeneration": meta.get("generation", 1), "phase": "Failed", "reason": str(exc)[:256],
                "conditions": [control.condition("Ready", False, "ProviderReconcileFailed")],
            }, meta["namespace"])


def authenticate_executor(kube, authorization):
    import jwt
    prefix, _, token = authorization.partition(" ")
    if prefix != "Bearer" or not token:
        raise PermissionError
    kid = jwt.get_unverified_header(token)["kid"]
    jwks = kube.request("GET", "/openid/v1/jwks")
    key, = [key for key in jwks["keys"] if key.get("kid") == kid and key["kty"] == "RSA"]
    claims = jwt.decode(token, jwt.PyJWK.from_dict(key, algorithm="RS256").key,
                        algorithms=["RS256"], audience="biziops-postgresql-provider",
                        issuer="https://kubernetes.default.svc.cluster.local",
                        options={"require": ["exp", "iat", "sub"]})
    if claims["sub"] != "system:serviceaccount:tenant-infrastructure:workload-executor":
        raise PermissionError


def query_target(kube, tenant, ref):
    if (tenant in {"admin", "platform", "personal-standard"} or not NAME_RE.fullmatch(tenant)
            or not ref.startswith(tenant + "/")
            or not re.fullmatch(r"[a-z0-9-]+(/[a-z0-9][a-z0-9._-]*){2}", ref)):
        raise PermissionError
    name = "db-" + hashlib.sha256(ref.encode()).hexdigest()[:32]
    item, = [i for i in kube.list("tenantserviceinstances")
             if i["metadata"]["name"] == name and i["spec"].get("tenantRef") == tenant]
    meta, spec, status = item["metadata"], item["spec"], item["status"]
    database, role = database_identity(tenant, name, meta["uid"])
    if (meta.get("deletionTimestamp") or meta["labels"]["tenancy.re8ch.com/tenant"] != tenant
            or spec["serviceClass"] != SERVICE_CLASS or spec["plan"] != "standard"
            or spec["lifecycle"] != "Requested" or status["phase"] != "Ready"
            or status["observedGeneration"] != meta["generation"]
            or status["access"]["databaseRef"] != f"pigsty://pg-re8ch/{database}"):
        raise PermissionError
    credential_id = hashlib.sha256(f"postgresql\0{tenant}\0{meta['uid']}".encode()).hexdigest()[:32]
    if status["access"]["accessRef"] != f"credential://postgresql/{tenant}/{credential_id}":
        raise PermissionError
    secret = kube.get("secrets", "postgresql-" + credential_id, "credential-broker", "api/v1")
    labels = secret["metadata"]["labels"]
    data = secret["data"]
    if (labels["credentials.re8ch.com/tenant"] != tenant
            or labels["credentials.re8ch.com/provider"] != "postgresql"
            or base64.b64decode(data["database"]).decode() != database
            or base64.b64decode(data["username"]).decode() != role):
        raise PermissionError
    return database, role, base64.b64decode(data["password"]).decode(), int(spec["parameters"]["storageGiB"]) * 2**30


def public_metadata_select(stmt):
    """Allow only simple projections of the caller's visible public tables and columns."""
    select = stmt.get("SelectStmt", {})
    sources = select.get("fromClause", [])
    if len(sources) != 1:
        return False
    source = sources[0].get("RangeVar", {})
    if source.get("schemaname") != "information_schema":
        return False
    if (source.get("relname") not in {"tables", "columns"}
            or set(source) - {"relname", "schemaname", "inh", "relpersistence", "location"}
            or set(select) - {"fromClause", "targetList", "whereClause", "sortClause", "limitOption", "op"}):
        raise PermissionError

    def column(expr):
        fields = expr.get("ColumnRef", {}).get("fields", [])
        if len(fields) != 1 or "String" not in fields[0]:
            raise PermissionError
        return fields[0]["String"]["sval"]

    for target in select["targetList"]:
        column(target["ResTarget"]["val"])
    for sort in select.get("sortClause", []):
        if "useOp" in sort["SortBy"]:
            raise PermissionError
        column(sort["SortBy"]["node"])

    where = select.get("whereClause", {})
    if where.get("BoolExpr", {}).get("boolop") == "AND_EXPR":
        filters = where["BoolExpr"]["args"]
    else:
        filters = [where]
    public = False
    for predicate in filters:
        expr = predicate.get("A_Expr", {})
        if expr.get("kind") != "AEXPR_OP" or expr.get("name") != [{"String": {"sval": "="}}]:
            raise PermissionError
        name = column(expr["lexpr"])
        value = expr["rexpr"].get("A_Const", {}).get("sval", {}).get("sval")
        if name == "table_schema" and value == "public":
            public = True
        elif name != "table_name" or not isinstance(value, str):
            raise PermissionError
    if not public:
        raise PermissionError
    return True


def query_kind(query):
    from pglast.parser import parse_sql_json
    stmt, = json.loads(parse_sql_json(query))["stmts"]
    kind, = stmt["stmt"]
    allowed = {"CreateStmt", "InsertStmt", "SelectStmt", "UpdateStmt", "DeleteStmt",
               "TruncateStmt", "DropStmt", "IndexStmt", "AlterTableStmt"}
    if kind not in allowed:
        raise PermissionError
    if kind == "DropStmt" and stmt["stmt"][kind]["removeType"] != "OBJECT_TABLE":
        raise PermissionError

    def check(value):
        if isinstance(value, list):
            for item in value:
                check(item)
        elif isinstance(value, dict):
            if value.get("schemaname", "public") != "public":
                raise PermissionError
            if "FuncCall" in value:
                names = [n["String"]["sval"] for n in value["FuncCall"]["funcname"]]
                if len(names) != 1 or names[0] not in {"count", "min", "max", "avg", "sum", "now", "lower", "upper", "length", "gen_random_uuid"}:
                    raise PermissionError
            if "withClause" in value or "intoClause" in value or "AlterOwnerStmt" in value:
                raise PermissionError
            for child in value.values():
                check(child)
    if not public_metadata_select(stmt["stmt"]):
        check(stmt)
    return kind


def run_query(target, query):
    import psycopg
    database, role, password, quota = target
    if not isinstance(query, str) or not 1 <= len(query.encode()) <= 16384:
        raise ValueError
    kind = query_kind(query)
    # A dedicated tenant login on a fresh connection. No elevated session or SET ROLE.
    with psycopg.connect(host=os.getenv("PIGSTY_PRIMARY_HOST", "pg-re8ch-primary.pigsty-external.svc.cluster.local"),
                         port=os.getenv("PIGSTY_PRIMARY_PORT", "5432"), user=role, password=password,
                         dbname=database, connect_timeout=5, options="-c search_path=pg_catalog,public -c statement_timeout=10000 -c lock_timeout=2000") as conn:
        with conn.cursor() as cursor:
            cursor.execute("SET LOCAL search_path=pg_catalog")
            cursor.execute("""SELECT current_database(), current_user FROM pg_roles WHERE rolname=current_user
                AND NOT (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls)
                AND NOT EXISTS (SELECT FROM pg_database WHERE datname=current_database() AND datdba=pg_roles.oid)
                AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=pg_roles.oid)""")
            if cursor.fetchone() != (database, role):
                raise PermissionError
            cursor.execute("SELECT pg_database_size(current_database())")
            before = cursor.fetchone()[0]
            if before >= quota and kind not in {"DropStmt", "TruncateStmt", "SelectStmt"}:
                raise PermissionError
            cursor.execute("SET LOCAL search_path=public")
            cursor.execute(query, prepare=True)
            columns = [c.name for c in cursor.description or []]
            rows = cursor.fetchmany(101) if columns else []
            payload = json.dumps(dict(columns=columns, rows=rows[:100], rowCount=cursor.rowcount,
                                      truncated=len(rows) > 100), default=str, allow_nan=False).encode()
            if len(payload) > 262144:
                raise ValueError
            cursor.execute("SET LOCAL search_path=pg_catalog")
            cursor.execute("SELECT pg_database_size(current_database())")
            if cursor.fetchone()[0] > max(before, quota):
                raise PermissionError
            return payload


LOOP_STALE_SECONDS = 600
LAST_PASS = time.monotonic()


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path == "/livez" and time.monotonic() - LAST_PASS > LOOP_STALE_SECONDS:
            self.send_error(503, "reconcile loop is stale"); return
        if self.path in {"/livez", "/readyz"}:
            self.send_response(200); self.end_headers(); return
        self.send_error(404)

    def do_POST(self) -> None:
        if self.path != "/v1/query":
            self.send_error(404)
            return
        try:
            kube = control.Kubernetes()
            authenticate_executor(kube, self.headers.get("Authorization", ""))
            length = int(self.headers["Content-Length"])
            if not 1 <= length <= 131072:
                raise ValueError
            body = json.loads(self.rfile.read(length))
            target = query_target(kube, body["tenantRef"], body["serviceRef"])
        except Exception:
            self.send_error(403)
            return
        try:
            payload = run_query(target, body["query"])
        except Exception:
            self.send_error(422)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt: str, *args: Any) -> None:
        LOG.info(fmt, *args)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    kube = control.Kubernetes()
    threading.Thread(target=lambda: _loop(kube), daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0", int(os.getenv("LISTEN_PORT", "8080"))), Handler).serve_forever()


def _loop(kube: control.Kubernetes) -> None:
    global LAST_PASS
    while True:
        try:
            run_once(kube)
        except Exception:
            LOG.exception("PostgreSQL reconcile pass failed")
        # A failed pass still counts: a restart does not fix an unavailable API.
        LAST_PASS = time.monotonic()
        time.sleep(15)


if __name__ == "__main__":
    main()
