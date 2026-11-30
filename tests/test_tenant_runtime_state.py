import hashlib
from pathlib import Path
import importlib.util
import shutil
import subprocess
import sys
import tempfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
MIGRATION = ROOT / "operations/supabase-billing/tenant-runtime-state.sql"
WORKLOAD_MIGRATION = ROOT / "operations/supabase-billing/tenant-runtime-collaboration-workload-v1.sql"
WORKLOAD_MIGRATION_SHA256 = ROOT / "operations/supabase-billing/tenant-runtime-collaboration-workload-v1.sha256"
CONTROL = ROOT / "clusters/re8ch/components/ai-operations/tenant_control_controller.py"
control_spec = importlib.util.spec_from_file_location("tenant_control_controller", CONTROL)
control = importlib.util.module_from_spec(control_spec)
control_spec.loader.exec_module(control)
sys.modules["tenant_control_controller"] = control
PROVIDER = ROOT / "platform/apps/postgresql-provider/postgresql_provider.py"
provider_spec = importlib.util.spec_from_file_location("postgresql_provider_runtime_test", PROVIDER)
provider = importlib.util.module_from_spec(provider_spec)
provider_spec.loader.exec_module(provider)


@pytest.fixture
def runtime_database(tmp_path):
    if not all(shutil.which(name) for name in ("initdb", "pg_ctl", "psql")):
        pytest.skip("local PostgreSQL binaries unavailable")
    data = tmp_path / "data"
    socket = Path(tempfile.mkdtemp(prefix="tenant-runtime-pg-", dir="/tmp"))
    subprocess.run(["initdb", "-D", str(data), "-A", "trust", "--no-instructions"],
                   check=True, capture_output=True, text=True)
    subprocess.run(["pg_ctl", "-D", str(data), "-l", str(tmp_path / "postgres.log"),
                    "-o", f"-k {socket} -c listen_addresses=''", "-w", "start"],
                   check=True, capture_output=True, text=True)

    def sql(statement):
        result = subprocess.run(["psql", "-X", "-v", "ON_ERROR_STOP=1", "-h", str(socket),
                                 "-d", "postgres", "-Atqc", statement],
                                capture_output=True, text=True)
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    try:
        sql("""
          create role re8ch_billing_owner;
          create role re8ch_billing_migrator;
          create role billing_commerce_runtime;
          create role mcp_catalog_runtime;
          grant re8ch_billing_owner to re8ch_billing_migrator;
          grant billing_commerce_runtime to re8ch_billing_migrator with admin option;
          alter database postgres owner to re8ch_billing_owner;
        """)
        sql(MIGRATION.read_text())
        sql(provider.CATALOG_RUNTIME_TENANT_AUTHORIZATION_SQL)
        yield sql
    finally:
        subprocess.run(["pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop"],
                       check=True, capture_output=True, text=True)
        socket.rmdir()


def test_runtime_schema_covers_existing_state_stores(runtime_database):
    sql = runtime_database
    tables = sql("""
      select table_name from information_schema.tables
      where table_schema='tenant_runtime' order by table_name
    """).splitlines()
    assert set(tables) == {
        "admin_database_operations", "bindings", "cluster_connections",
        "cluster_registrations", "collaboration_connections", "collaboration_writes",
        "credential_adoptions", "credential_redemptions", "dynamic_skills", "instances",
        "mcp_catalog_heads", "mcp_catalog_outbox", "mcp_catalog_revisions", "operations",
        "received_usage", "tool_registrations", "usage_outbox",
    }
    assert sql("select has_schema_privilege('billing_commerce_runtime','tenant_runtime','usage')") == "t"


def test_tool_registration_projection_is_immutable_and_runtime_scoped(runtime_database):
    sql = runtime_database
    assert sql("""
      select relrowsecurity from pg_class c join pg_namespace n on n.oid=c.relnamespace
      where n.nspname='tenant_runtime' and c.relname='tool_registrations'
    """) == "t"
    assert sql("select has_table_privilege('public','tenant_runtime.tool_registrations','select')") == "f"
    assert sql("select has_table_privilege('billing_commerce_runtime','tenant_runtime.tool_registrations','select,insert')") == "t"
    assert sql("select has_table_privilege('billing_commerce_runtime','tenant_runtime.tool_registrations','update,delete')") == "f"
    sql("""
      set role billing_commerce_runtime;
      set search_path=tenant_runtime,public;
      insert into mcp_catalog_revisions(revision,tenant_ref,service_name,definition_json,state,
        operation_key,actor,created_at)
      values('mcp_revision','re8ch','catalog','{}','active','operation-1','subject-1',
        '2026-11-29T00:00:00Z');
      insert into tool_registrations(registration_ref,revision,tenant_ref,service_name,tool_name,
        input_schema_json,tool_definition_json,schema_sha256,definition_sha256,created_at)
      values('toolreg_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','mcp_revision','re8ch','catalog',
        'catalog_search','{}','{}',repeat('a',64),repeat('b',64),'2026-11-29T00:00:00Z')
      on conflict (revision,tool_name) do nothing;
      insert into tool_registrations(registration_ref,revision,tenant_ref,service_name,tool_name,
        input_schema_json,tool_definition_json,schema_sha256,definition_sha256,created_at)
      values('toolreg_aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa','mcp_revision','re8ch','catalog',
        'catalog_search','{}','{}',repeat('a',64),repeat('b',64),'2026-11-29T00:00:00Z')
      on conflict (revision,tool_name) do nothing;
    """)
    assert sql("select count(*) from tenant_runtime.tool_registrations") == "1"


def test_runtime_role_can_persist_opaque_state(runtime_database):
    sql = runtime_database
    sql("""
      set role billing_commerce_runtime;
      set search_path=tenant_runtime,public;
      insert into credential_redemptions(token_hash,credential_ref,tenant,expires_at)
      values(repeat('a',64),'credential_ref_opaque','re8ch',4102444800);
      insert into instances(resource_ref,tenant_ref,name,service_class,state,spec_json,
        generation,created_at,updated_at)
      values('resource_ref_opaque','re8ch','commerce','database','Ready','{}',1,
        '2026-11-29T00:00:00Z','2026-11-29T00:00:00Z');
    """)
    assert sql("select tenant from tenant_runtime.credential_redemptions") == "re8ch"
    assert sql("select state from tenant_runtime.instances") == "Ready"


def test_collaboration_workload_migration_preserves_records_and_enforces_one_mailbox(runtime_database):
    sql = runtime_database
    sql("""
      insert into tenant_runtime.collaboration_connections(
        ref,tenant,subject,request_hash,scopes,state,account_id,expires)
      values('collaboration://0123456789abcdef0123456789abcdef','re8ch','owner',
        'hash','["mail.read"]','Ready','account',4102444800)
    """)
    sql(WORKLOAD_MIGRATION.read_text())
    assert sql("""
      select subject || ':' || workload_subject
      from tenant_runtime.collaboration_connections
      where ref='collaboration://0123456789abcdef0123456789abcdef'
    """) == "owner:"
    sql("""
      update tenant_runtime.collaboration_connections set workload_subject='workload:aurora'
      where ref='collaboration://0123456789abcdef0123456789abcdef';
      insert into tenant_runtime.collaboration_connections(
        ref,tenant,subject,workload_subject,request_hash,scopes,state)
      values('collaboration://abcdefabcdefabcdefabcdefabcdefab','other','owner',
        'workload:aurora','hash','["mail.read"]','Ready')
    """)
    assert sql("select count(*) from tenant_runtime.collaboration_connections") == "2"
    with pytest.raises(AssertionError):
        sql("""
          insert into tenant_runtime.collaboration_connections(
            ref,tenant,subject,workload_subject,request_hash,scopes,state)
          values('collaboration://11111111111111111111111111111111','re8ch','owner',
            'workload:aurora','hash','["mail.read"]','Ready')
        """)


def test_catalog_runtime_profile_is_explicit_and_matches_tenant_mcp_state(runtime_database):
    sql = runtime_database
    table_grants = {
        "admin_database_operations": "select,insert,update",
        "bindings": "select,insert,update",
        "cluster_connections": "select,update",
        "cluster_registrations": "select,insert",
        "collaboration_connections": "select,insert,update,delete",
        "collaboration_writes": "select,insert,update",
        "credential_adoptions": "select,update",
        "credential_redemptions": "select,insert,update",
        "dynamic_skills": "select,insert,update",
        "instances": "select,insert,update",
        "mcp_catalog_heads": "select,insert,update,delete",
        "mcp_catalog_outbox": "select,insert",
        "mcp_catalog_revisions": "select,insert",
        "operations": "select,insert",
        "received_usage": "select,insert",
        "tool_registrations": "select,insert",
        "usage_outbox": "select",
    }
    assert sql("select has_schema_privilege('mcp_catalog_runtime','tenant_runtime','usage')") == "t"
    assert sql("select has_schema_privilege('mcp_catalog_runtime','tenant_runtime','create')") == "f"
    for table, expected in table_grants.items():
        for privilege in ("select", "insert", "update", "delete"):
            actual = sql(
                f"select has_table_privilege('mcp_catalog_runtime','tenant_runtime.{table}','{privilege}')"
            )
            assert actual == ("t" if privilege in expected.split(",") else "f"), (table, privilege)
    assert sql("""
      select has_sequence_privilege(
        'mcp_catalog_runtime','tenant_runtime.mcp_catalog_outbox_sequence_seq','usage,select')
    """) == "t"
    assert sql("""
      select string_agg(r.rolname,',' order by r.rolname)
      from pg_policy p cross join lateral unnest(p.polroles) role_oid
      join pg_roles r on r.oid=role_oid
      where p.polname='tool_registrations_runtime_read'
    """) == "billing_commerce_runtime,mcp_catalog_runtime"
    assert sql("""
      select string_agg(r.rolname,',' order by r.rolname)
      from pg_policy p cross join lateral unnest(p.polroles) role_oid
      join pg_roles r on r.oid=role_oid
      where p.polname='tool_registrations_runtime_insert'
    """) == "billing_commerce_runtime,mcp_catalog_runtime"
    assert sql("""
      set role mcp_catalog_runtime;
      set search_path=tenant_runtime,public;
      insert into mcp_catalog_revisions(revision,tenant_ref,service_name,definition_json,state,
        operation_key,actor,created_at)
      values('catalog_runtime_revision','re8ch','catalog','{}','active',
        'catalog-runtime-operation','catalog-runtime','2026-11-29T00:00:00Z');
      insert into tool_registrations(registration_ref,revision,tenant_ref,service_name,tool_name,
        input_schema_json,tool_definition_json,schema_sha256,definition_sha256,created_at)
      values('toolreg_bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb','catalog_runtime_revision','re8ch',
        'catalog','catalog_search','{}','{}',repeat('c',64),repeat('d',64),
        '2026-11-29T00:00:00Z');
      select count(*) from tool_registrations where revision='catalog_runtime_revision';
    """) == "1"


def test_catalog_runtime_profile_does_not_use_future_object_wildcard_grants():
    profile = provider.CATALOG_RUNTIME_TENANT_AUTHORIZATION_SQL.lower()
    assert "grant select on all tables" not in profile
    assert "grant insert on all tables" not in profile
    assert "grant update on all tables" not in profile
    assert "grant delete on all tables" not in profile
    assert "grant all" not in profile
    assert "bypassrls" not in profile


def test_migration_is_bounded_and_contains_no_credential_values():
    migration = MIGRATION.read_text().lower()
    assert migration.count("set local role re8ch_billing_migrator") == 1
    assert "set session authorization" not in migration
    assert "password" not in migration
    assert "token text" not in migration
    workload = WORKLOAD_MIGRATION.read_text().lower()
    recorded = WORKLOAD_MIGRATION_SHA256.read_text().split()[0]
    assert hashlib.sha256(WORKLOAD_MIGRATION.read_bytes()).hexdigest() == recorded
    assert workload.count("set local role re8ch_billing_migrator") == 1
    assert "password" not in workload
    assert "token" not in workload
