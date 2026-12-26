from pathlib import Path
import shutil
import subprocess
import tempfile

import pytest


ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "operations/supabase-billing"

SERVER = "mcpsrv_" + "1" * 32
TOOL = "mcptool_" + "2" * 32
REVISION = "mcprev_" + "3" * 32
REGISTRATION = "mcpreg_" + "4" * 32
REQUESTOR = "11111111-1111-1111-1111-111111111111"
REVIEWER = "22222222-2222-2222-2222-222222222222"
DIGEST = "a" * 64

DEFINITION_SQL = """jsonb_build_object(
  'class','integration.mcp.managed.v1',
  'endpoint','https://mcp.supabase.com/mcp',
  'protocol','streamable-http',
  'upstreamRevision','release:mcp-server-supabase-v0.21.0',
  'authMode','oauth-forward',
  'bindingRef','oauthcl_abcdefghijklmnop',
  'health','ready',
  'meters',jsonb_build_object('requests','request'),
  'shared',false
)"""
INPUT_SCHEMA_SQL = """jsonb_build_object(
  'type','object','properties',jsonb_build_object('schemas',jsonb_build_object('type','array'))
)"""
TOOL_DEFINITION_SQL = """jsonb_build_object(
  'upstreamName','list_tables','description','List tables through the official Supabase MCP'
)"""


def submission_sql(definition=DEFINITION_SQL, input_schema=INPUT_SCHEMA_SQL,
                   tool_definition=TOOL_DEFINITION_SQL, audiences="jsonb_build_array('org_one')",
                   revision_number=1):
    return f"""jsonb_build_object(
      'serverRef','{SERVER}','slug','supabase','displayName','Official Supabase MCP',
      'serviceInstanceRef','service://org_one/supabase-mcp',
      'revisionRef','{REVISION}','revisionNumber',{revision_number},
      'definition',{definition},'definitionSha256',bifurcate.mcp_json_sha256({definition}),
      'audienceOrgRefs',{audiences},
      'tools',jsonb_build_array(jsonb_build_object(
        'toolRef','{TOOL}','name','supabase_list_tables',
        'inputSchema',{input_schema},'schemaSha256',bifurcate.mcp_json_sha256({input_schema}),
        'toolDefinition',{tool_definition},
        'toolDefinitionSha256',bifurcate.mcp_json_sha256({tool_definition})
      ))
    )"""


@pytest.fixture
def catalog_database(tmp_path):
    if not all(shutil.which(name) for name in ("initdb", "pg_ctl", "psql")):
        pytest.skip("local PostgreSQL binaries unavailable")
    data = tmp_path / "data"
    socket = Path(tempfile.mkdtemp(prefix="dynamic-catalog-pg-", dir="/tmp"))
    subprocess.run(["initdb", "-D", str(data), "-A", "trust", "--no-instructions"],
                   check=True, capture_output=True, text=True)
    subprocess.run(["pg_ctl", "-D", str(data), "-l", str(tmp_path / "postgres.log"),
                    "-o", f"-k {socket} -c listen_addresses=''", "-w", "start"],
                   check=True, capture_output=True, text=True)

    def sql(statement, succeeds=True):
        result = subprocess.run(["psql", "-X", "-v", "ON_ERROR_STOP=1", "-h", str(socket),
                                 "-d", "postgres", "-Atqc", statement],
                                capture_output=True, text=True)
        if succeeds:
            assert result.returncode == 0, result.stderr
        else:
            assert result.returncode != 0
        return result.stdout.strip(), result.stderr.strip()

    try:
        sql("""
          create role re8ch_billing_owner;
          create role re8ch_billing_migrator;
          create role billing_commerce_runtime;
          create role billing_supabase_pgrst_rw login;
          create role billing_supabase_pgrst_ro login;
          grant re8ch_billing_owner to re8ch_billing_migrator;
          grant billing_commerce_runtime to re8ch_billing_migrator with admin option;
          alter database postgres owner to re8ch_billing_owner;
        """)
        sql((BASE / "dynamic-mcp-catalog-authority.sql").read_text())
        assert sql(f"select * from bifurcate_api.submit_mcp_server_revision("
                   f"'org_one','{REQUESTOR}',{submission_sql()})")[0] == \
            f"{SERVER}|{REVISION}|sealed"
        yield sql
    finally:
        subprocess.run(["pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop"],
                       check=True, capture_output=True, text=True)
        socket.rmdir()


def request_registration(sql):
    return sql(f"""
      select * from bifurcate_api.request_mcp_catalog_registration(
        '{REGISTRATION}', 'org_one', '{SERVER}', '{REVISION}', '{REQUESTOR}',
        'create-catalog', '{DIGEST}', 'oauthcl_abcdefghijklmnop');
    """)[0]


def test_registration_is_idempotent_and_outbox_is_transactional(catalog_database):
    sql = catalog_database
    assert request_registration(sql) == f"{REGISTRATION}|requested|f"
    assert request_registration(sql) == f"{REGISTRATION}|requested|t"
    assert sql("select event_type from bifurcate.mcp_catalog_outbox order by event_id")[0] == \
        "catalog.registration.requested"
    _, error = sql(f"""
      select * from bifurcate_api.request_mcp_catalog_registration(
        '{REGISTRATION}', 'org_one', '{SERVER}', '{REVISION}', '{REQUESTOR}',
        'create-catalog', '{'c' * 64}', 'oauthcl_abcdefghijklmnop');
    """, succeeds=False)
    assert "different registration content" in error


def test_publication_requires_separation_of_duties_and_sealed_revision(catalog_database):
    sql = catalog_database
    request_registration(sql)
    sql(f"select * from bifurcate_api.transition_mcp_catalog_registration('{REGISTRATION}',"
        f"'requested','validated','{REQUESTOR}',null)")
    _, error = sql(f"select * from bifurcate_api.transition_mcp_catalog_registration("
                   f"'{REGISTRATION}','validated','approved','{REQUESTOR}',null)", succeeds=False)
    assert "different subject" in error
    sql(f"select * from bifurcate_api.transition_mcp_catalog_registration('{REGISTRATION}',"
        f"'validated','approved','{REVIEWER}',null)")
    assert sql(f"select * from bifurcate_api.transition_mcp_catalog_registration("
               f"'{REGISTRATION}','approved','published','{REVIEWER}',null)")[0] == \
        f"{REGISTRATION}|published"


def test_activation_exposes_one_atomic_revision_and_preserves_history(catalog_database):
    sql = catalog_database
    request_registration(sql)
    sql(f"select * from bifurcate_api.transition_mcp_catalog_registration('{REGISTRATION}',"
        f"'requested','validated','{REQUESTOR}',null)")
    sql(f"select * from bifurcate_api.transition_mcp_catalog_registration('{REGISTRATION}',"
        f"'validated','approved','{REVIEWER}',null)")
    sql(f"select * from bifurcate_api.transition_mcp_catalog_registration('{REGISTRATION}',"
        f"'approved','published','{REVIEWER}',null)")
    assert sql(f"select * from bifurcate_api.activate_mcp_catalog_revision("
               f"'{REGISTRATION}','{REVIEWER}')")[0] == f"{SERVER}|{REVISION}|1"
    _, error = sql(f"select * from bifurcate_api.activate_mcp_catalog_revision("
                   f"'{REGISTRATION}','{REVIEWER}',null)", succeeds=False)
    assert "active MCP revision changed" in error
    expected_schema = sql(f"select bifurcate.mcp_json_sha256({INPUT_SCHEMA_SQL})")[0]
    assert sql("select audience_org_ref || '|' || tool_name || '|' || schema_sha256 "
               "from bifurcate.active_mcp_catalog")[0] == \
        f"org_one|supabase_list_tables|{expected_schema}"
    assert sql("select count(*) from bifurcate.active_mcp_catalog "
               "where audience_org_ref='org_two'")[0] == "0"
    assert sql("select count(*) from bifurcate.mcp_catalog_outbox")[0] == "5"
    _, error = sql(f"update bifurcate.mcp_revision_tools set ordinal=1 "
                   f"where revision_ref='{REVISION}'", succeeds=False)
    assert "sealed MCP revision tools are immutable" in error


def test_runtime_role_only_sees_bounded_projection_and_rpcs(catalog_database):
    sql = catalog_database
    assert sql("select has_table_privilege('billing_commerce_runtime',"
               "'bifurcate.active_mcp_catalog','select')")[0] == "t"
    assert sql("select has_table_privilege('billing_commerce_runtime',"
               "'bifurcate.mcp_catalog_registrations','select')")[0] == "f"
    assert sql("select has_table_privilege('billing_commerce_runtime',"
               "'bifurcate.mcp_catalog_outbox','select')")[0] == "f"
    assert sql("select has_function_privilege('billing_commerce_runtime',"
               "'bifurcate_api.submit_mcp_server_revision(text,uuid,jsonb)',"
               "'execute')")[0] == "t"
    assert sql("select has_function_privilege('billing_commerce_runtime',"
               "'bifurcate_api.request_mcp_catalog_registration(text,text,text,text,uuid,text,text,text)',"
               "'execute')")[0] == "t"
    assert sql("select has_function_privilege('billing_commerce_runtime',"
               "'bifurcate_api.claim_mcp_catalog_projection_events(integer)',"
               "'execute')")[0] == "t"
    assert sql("select has_function_privilege('billing_commerce_runtime',"
               "'bifurcate_api.ack_mcp_catalog_projection_event(bigint)',"
               "'execute')")[0] == "t"


def test_migration_replay_preserves_rows_and_leaves_legacy_checks_unvalidated(catalog_database):
    sql = catalog_database
    sql((BASE / "dynamic-mcp-catalog-authority.sql").read_text())
    assert sql("select count(*) from bifurcate.mcp_server_revisions")[0] == "1"
    assert sql("select string_agg(conname || ':' || convalidated, ',' order by conname) "
               "from pg_constraint where conname in ("
               "'mcp_servers_dynamic_owner_check',"
               "'mcp_server_revisions_upstream_definition_check',"
               "'mcp_revision_tools_tool_definition_sha256_check')")[0] == \
        "mcp_revision_tools_tool_definition_sha256_check:false," \
        "mcp_server_revisions_upstream_definition_check:false," \
        "mcp_servers_dynamic_owner_check:false"


@pytest.mark.parametrize("sensitive_key", [
    "apiKey", "x-api-key", "accessToken", "refreshToken", "clientSecret", "privateKey",
])
def test_submission_rejects_embedded_sensitive_keys(catalog_database, sensitive_key):
    sql = catalog_database
    second_revision = "mcprev_" + "5" * 32
    second_tool = "mcptool_" + "6" * 32
    unsafe_schema = f"jsonb_build_object('type','object','properties',jsonb_build_object('{sensitive_key}',jsonb_build_object('type','string')))"
    payload = submission_sql(input_schema=unsafe_schema, revision_number=2).replace(REVISION, second_revision).replace(TOOL, second_tool)
    _, error = sql(f"select * from bifurcate_api.submit_mcp_server_revision("
                   f"'org_one','{REQUESTOR}',{payload})", succeeds=False)
    assert "invalid MCP tool submission shape" in error


def test_submission_recomputes_hashes_and_rejects_admin_audience(catalog_database):
    sql = catalog_database
    second_revision = "mcprev_" + "7" * 32
    second_tool = "mcptool_" + "8" * 32
    payload = submission_sql(revision_number=2).replace(REVISION, second_revision).replace(TOOL, second_tool)
    wrong_digest = payload.replace(f"bifurcate.mcp_json_sha256({DEFINITION_SQL})", f"'{DIGEST}'", 1)
    _, error = sql(f"select * from bifurcate_api.submit_mcp_server_revision("
                   f"'org_one','{REQUESTOR}',{wrong_digest})", succeeds=False)
    assert "invalid MCP revision definition" in error
    admin_payload = submission_sql(audiences="jsonb_build_array('admin')", revision_number=2).replace(
        REVISION, second_revision).replace(TOOL, second_tool)
    _, error = sql(f"select * from bifurcate_api.submit_mcp_server_revision("
                   f"'org_one','{REQUESTOR}',{admin_payload})", succeeds=False)
    assert "Admin audiences" in error

