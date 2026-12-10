"""Exercise the public/private Agent Town status boundary in isolated PostgreSQL."""

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "operations/supabase-identity/agent-town-presence.yaml"
CODEX_MANIFEST = ROOT / "operations/supabase-identity/codex-session-presence.yaml"
ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"


@pytest.fixture
def postgres(tmp_path):
    if not all(shutil.which(name) for name in ("initdb", "pg_ctl", "psql")):
        pytest.skip("local PostgreSQL binaries unavailable")
    data = tmp_path / "data"
    socket = Path(tempfile.mkdtemp(prefix="agent-presence-pg-", dir="/tmp"))
    subprocess.run(
        ["initdb", "-D", str(data), "-A", "trust", "--no-instructions"],
        check=True, capture_output=True, text=True,
    )
    subprocess.run(
        ["pg_ctl", "-D", str(data), "-l", str(tmp_path / "postgres.log"),
         "-o", f"-k {socket} -c listen_addresses=''", "-w", "start"],
        check=True, capture_output=True, text=True,
    )

    def sql(statement, *, expect_failure=False):
        result = subprocess.run(
            ["psql", "-X", "-v", "ON_ERROR_STOP=1", "-h", str(socket),
             "-d", "postgres", "-Atqc", statement],
            capture_output=True, text=True,
        )
        if expect_failure:
            assert result.returncode != 0, result.stdout
            return result.stderr
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    try:
        yield sql
    finally:
        subprocess.run(
            ["pg_ctl", "-D", str(data), "-m", "immediate", "-w", "stop"],
            check=True, capture_output=True, text=True,
        )
        socket.rmdir()


@pytest.fixture
def presence_db(postgres):
    postgres(f"""
      create role supabase_admin superuser;
      create role service_role; create role authenticated; create role anon;
      create schema auth; create schema core; create schema api;
      create table auth.users (id uuid primary key, deleted_at timestamptz);
      create table core.organizations (tenant_ref text primary key, status text);
      create table core.organization_members (
        tenant_ref text, user_id uuid, status text, role text,
        primary key (tenant_ref, user_id));
      create table core.user_active_organizations (user_id uuid primary key, tenant_ref text);
      create function api.current_user_id() returns uuid language sql stable as
        $$ select nullif(current_setting('request.jwt.claim.sub', true), '')::uuid $$;
      create function core.can_access_tenant_resources(p_user_id uuid, p_tenant_ref text)
      returns boolean language sql stable security definer as $$
        select p_user_id = api.current_user_id() and exists (
          select 1 from core.organization_members m
          join core.organizations o using (tenant_ref)
          join core.user_active_organizations a on a.user_id=m.user_id and a.tenant_ref=m.tenant_ref
          where m.user_id=p_user_id and m.tenant_ref=p_tenant_ref
            and m.status='active' and o.status='active')
      $$;
      insert into auth.users values ('{ALICE}',null),('{BOB}',null);
      insert into core.organizations values
        ('re8ch','active'),('acme','active'),('other','active');
      insert into core.organization_members values
        ('acme','{ALICE}','active','member'),('other','{BOB}','active','member');
      insert into core.user_active_organizations values ('{ALICE}','acme'),('{BOB}','other');
    """)
    config_map, job = list(yaml.safe_load_all(MANIFEST.read_text()))
    postgres(config_map["data"]["migration.sql"])
    return postgres, config_map, job


@pytest.fixture
def codex_presence_db(presence_db):
    sql, _, _ = presence_db
    config_map, job = list(yaml.safe_load_all(CODEX_MANIFEST.read_text()))
    sql(config_map["data"]["migration.sql"])
    return sql, config_map, job


def heartbeat(sql, agent, event, state="working", activity="implementation", observed="now()"):
    return sql(f"""
      set role service_role;
      select api.record_agent_heartbeat('{agent}','{event}','{state}','{activity}',
        'running',{observed},'https://github.com/re8ch/service-backend/issues/3612',
        'https://github.com/re8ch/service-backend/pull/1');
    """)


def test_public_projection_derives_lease_state_and_exposes_no_private_fields(presence_db):
    sql, _, _ = presence_db
    heartbeat(sql, "centurion-aurora", "heartbeat-0001")
    public = sql("set role anon; select state||':'||activity_category from api.public_agent_presence() where agent_ref='centurion-aurora'")
    assert public == "working:implementation"
    sql("update core.agent_presence set heartbeat_at=now()-interval '2 minutes' where agent_ref='centurion-aurora'")
    assert sql("set role anon; select state from api.public_agent_presence() where agent_ref='centurion-aurora'") == "degraded"
    sql("update core.agent_presence set heartbeat_at=now()-interval '6 minutes' where agent_ref='centurion-aurora'")
    assert sql("set role anon; select state||':'||activity_category from api.public_agent_presence() where agent_ref='centurion-aurora'") == "offline:none"
    columns = sql("select string_agg(column_name,',' order by column_name) from information_schema.columns where table_schema='api' and table_name='public_agent_presence'")
    assert "private_payload" not in columns and "mailbox_refs" not in columns


def test_private_details_follow_active_authuserhub_organization(presence_db):
    sql, _, _ = presence_db
    sql("insert into core.agent_identities(agent_ref,tenant_ref,display_name,role_title) values ('acme-agent','acme','Acme','Worker'),('other-agent','other','Other','Worker')")
    for agent, event, task in (("acme-agent", "runtime-acme-1", "issue://acme/1"), ("other-agent", "runtime-other-1", "issue://other/1")):
        sql(f"""set role service_role; select api.upsert_agent_runtime_detail(
          '{agent}','{event}','{task}','checkpoint://{agent}/1','["mail://bounded/1"]',
          '["check://bounded/1"]','sandbox://{agent}','{{"currentAction":"review"}}',1)""")
    alice = sql(f"set role authenticated; set request.jwt.claim.sub='{ALICE}'; select agent_ref from api.my_agent_runtime_details()")
    bob = sql(f"set role authenticated; set request.jwt.claim.sub='{BOB}'; select agent_ref from api.my_agent_runtime_details()")
    assert alice == "acme-agent"
    assert bob == "other-agent"
    assert "permission denied" in sql("set role anon; select * from api.my_agent_runtime_details()", expect_failure=True)


def test_events_are_idempotent_and_stale_heartbeat_cannot_regress(presence_db):
    sql, _, _ = presence_db
    observed = sql("select now()")
    heartbeat(sql, "centurion-pulsar", "heartbeat-0002", observed=f"'{observed}'::timestamptz")
    heartbeat(sql, "centurion-pulsar", "heartbeat-0002", observed=f"'{observed}'::timestamptz")
    assert sql("select count(*) from core.agent_presence_events where agent_ref='centurion-pulsar'") == "1"
    error = sql("""
      set role service_role; select api.record_agent_heartbeat('centurion-pulsar','heartbeat-0002',
        'idle','none','running',now(),null,null)
    """, expect_failure=True)
    assert "already bound to different content" in error
    heartbeat(sql, "centurion-pulsar", "heartbeat-stale-0003", state="idle", activity="none", observed="now()-interval '1 hour'")
    assert sql("select reported_state from core.agent_presence where agent_ref='centurion-pulsar'") == "working"


def test_private_payload_rejects_secret_keys_and_revision_regression(presence_db):
    sql, _, _ = presence_db
    rejected = sql("""
      set role service_role; select api.upsert_agent_runtime_detail(
        'centurion-quasar','runtime-secret-1','issue://1','checkpoint://1','[]','[]',
        'sandbox://1','{"token":"must-not-persist"}',1)
    """, expect_failure=True)
    assert "forbidden secret-shaped keys" in rejected
    sql("""set role service_role; select api.upsert_agent_runtime_detail(
      'centurion-quasar','runtime-revision-2','issue://2','checkpoint://2','[]','[]',
      'sandbox://2','{"currentAction":"planning"}',2)""")
    sql("""set role service_role; select api.upsert_agent_runtime_detail(
      'centurion-quasar','runtime-revision-1','issue://old','checkpoint://old','[]','[]',
      'sandbox://old','{"currentAction":"old"}',1)""")
    assert sql("select revision||':'||current_task_ref from core.agent_runtime_details where agent_ref='centurion-quasar'") == "2:issue://2"


def test_manifest_is_wired_without_host_pinning():
    config_map, job = list(yaml.safe_load_all(MANIFEST.read_text()))
    assert config_map["metadata"]["name"] == job["metadata"]["name"]
    pod = job["spec"]["template"]["spec"]
    assert "nodeSelector" not in pod and "affinity" not in pod
    kustomization = yaml.safe_load((ROOT / "operations/supabase-identity/kustomization.yaml").read_text())
    assert "agent-town-presence.yaml" in kustomization["resources"]


def test_authenticated_codex_session_is_tenant_scoped_and_ephemeral(codex_presence_db):
    sql, _, _ = codex_presence_db
    result = sql(f"""
      set role authenticated; set request.jwt.claim.sub='{ALICE}';
      select api.upsert_my_codex_session_agent(
        'session-11111111','Sijie Codex','working','implementation');
    """)
    assert '"role_title": "Local Codex session"' in result
    agent_ref = sql("select agent_ref from core.ephemeral_agent_sessions")
    assert agent_ref.startswith("codex-")
    assert sql(f"select tenant_ref from core.agent_identities where agent_ref='{agent_ref}'") == "acme"
    assert sql("select count(*) from core.ephemeral_agent_sessions where session_key='session-11111111'") == "0"
    assert sql(f"select reported_state from core.agent_presence where agent_ref='{agent_ref}'") == "working"

    bob = sql(f"""
      set role authenticated; set request.jwt.claim.sub='{BOB}';
      select api.end_my_codex_session_agent('session-11111111');
    """)
    assert '"ended": false' in bob
    ended = sql(f"""
      set role authenticated; set request.jwt.claim.sub='{ALICE}';
      select api.end_my_codex_session_agent('session-11111111');
    """)
    assert '"ended": true' in ended
    assert sql(f"select count(*) from core.agent_identities where agent_ref='{agent_ref}'") == "0"


def test_codex_session_rpc_rejects_unauthenticated_and_invalid_input(codex_presence_db):
    sql, _, _ = codex_presence_db
    denied = sql("set role anon; select api.upsert_my_codex_session_agent('session-22222222')", expect_failure=True)
    assert "permission denied" in denied
    invalid = sql(f"""
      set role authenticated; set request.jwt.claim.sub='{ALICE}';
      select api.upsert_my_codex_session_agent('short');
    """, expect_failure=True)
    assert "8 through 160" in invalid


def test_expired_codex_sessions_are_pruned_for_directory_reads(codex_presence_db):
    sql, _, _ = codex_presence_db
    sql(f"""
      set role authenticated; set request.jwt.claim.sub='{ALICE}';
      select api.upsert_my_codex_session_agent('session-expired-1');
    """)
    agent_ref = sql("select agent_ref from core.ephemeral_agent_sessions")
    sql("update core.ephemeral_agent_sessions set expires_at=now()-interval '1 second'")
    assert sql(f"""
      set role authenticated; set request.jwt.claim.sub='{BOB}';
      select api.prune_expired_codex_session_agents();
    """) == "1"
    assert sql(f"select count(*) from core.agent_identities where agent_ref='{agent_ref}'") == "0"


def test_codex_presence_manifest_is_wired_and_unpinned():
    config_map, job = list(yaml.safe_load_all(CODEX_MANIFEST.read_text()))
    assert config_map["metadata"]["name"] == job["metadata"]["name"]
    pod = job["spec"]["template"]["spec"]
    assert "nodeSelector" not in pod and "affinity" not in pod
    resources = yaml.safe_load((ROOT / "operations/supabase-identity/kustomization.yaml").read_text())["resources"]
    assert "codex-session-presence.yaml" in resources


ACTIVITY_MANIFEST = ROOT / "operations/supabase-identity/agent-activity-ledger.yaml"


@pytest.fixture
def activity_db(codex_presence_db):
    sql, _, _ = codex_presence_db
    sql("create extension if not exists pgcrypto")
    config_map, job = list(yaml.safe_load_all(ACTIVITY_MANIFEST.read_text()))
    sql(config_map["data"]["migration.sql"])
    # The migration is re-applied by Job retries; it must stay idempotent.
    sql(config_map["data"]["migration.sql"])
    return sql


def as_user(user, statement):
    return f"set role authenticated; set request.jwt.claim.sub='{user}'; {statement}"


def test_session_agent_keeps_described_name_and_reports_harness(activity_db):
    sql = activity_db
    sql(as_user(ALICE, "select api.upsert_my_session_agent('mcp:claude-thread-1','claude','Claude · 插件线程','working','research','github:pr:8iops/re8ch-plugin#3')"))
    # An automatic heartbeat sends no name and no work ref; neither may be lost.
    result = sql(as_user(ALICE, "select api.upsert_my_session_agent('mcp:claude-thread-1','claude',null,'working','implementation')"))
    assert '"display_name": "Claude · 插件线程"' in result
    assert '"role_title": "Claude session"' in result
    assert '"public_work_url": "https://github.com/8iops/re8ch-plugin/pull/3"' in result
    assert '"work_ref": "github:pr:8iops/re8ch-plugin#3"' in result
    # The legacy Codex path still derives the same agent reference.
    legacy = sql(as_user(ALICE, "select api.upsert_my_codex_session_agent('mcp:claude-thread-1')"))
    assert sql("select count(*) from core.agent_identities where agent_ref like 'codex-%'") == "1"
    assert '"agent_ref": "codex-' in legacy


def test_subagent_requires_own_registered_parent(activity_db):
    sql = activity_db
    sql(as_user(ALICE, "select api.upsert_my_session_agent('mcp:parent-session','claude')"))
    child = sql(as_user(ALICE, "select api.upsert_my_session_agent('sub:reviewer-0001','claude','Reviewer subagent','working','review',null,'mcp:parent-session')"))
    assert '"role_title": "Claude subagent"' in child
    parent_ref = sql("select agent_ref from core.ephemeral_agent_sessions where parent_agent_ref is null")
    assert f'"parent_agent_ref": "{parent_ref}"' in child
    denied = sql(as_user(BOB, "select api.upsert_my_session_agent('sub:bob-child-01','codex',null,'working','review',null,'mcp:parent-session')"), expect_failure=True)
    assert "parent session is not registered" in denied


def test_activity_events_survive_session_pruning_and_count_attempts(activity_db):
    sql = activity_db
    sql(as_user(ALICE, "select api.upsert_my_session_agent('mcp:worker-session','codex',null,'working','research','agenttown:run:run-42')"))
    for outcome, error in (("tool_error", "'timeout'"), ("tool_error", "'timeout'"), ("ok", "null")):
        sql(as_user(ALICE, f"select api.record_my_agent_activity('mcp:worker-session','tool_call','research','grafana_query_loki_logs','{outcome}',{error},1200,'0.9.1')"))
    sql(as_user(ALICE, "select api.record_my_agent_activity('mcp:worker-session','tool_call','research','agent_directory_list','ok',null,40)"))
    attempts = sql("select string_agg(tool_name||':'||attempt_seq, ',' order by occurred_at, recorded_at) from core.agent_activity_events")
    assert attempts == "grafana_query_loki_logs:1,grafana_query_loki_logs:2,grafana_query_loki_logs:3,agent_directory_list:1"
    sql("update core.ephemeral_agent_sessions set expires_at=now()-interval '1 second'")
    assert sql(as_user(ALICE, "select api.prune_expired_codex_session_agents()")) == "1"
    assert sql("select count(*) from core.agent_activity_events") == "4"
    rows = sql(as_user(ALICE, "select harness||'|'||work_ref||'|'||coalesce(error_class,'-') from api.my_agent_activity_events(now()-interval '1 hour') limit 1"))
    assert rows == "codex|agenttown:run:run-42|timeout"
    assert sql(as_user(BOB, "select count(*) from api.my_agent_activity_events(now()-interval '1 hour')")) == "0"


def test_activity_rpc_rejects_unregistered_sessions_and_bad_input(activity_db):
    sql = activity_db
    assert "session is not registered" in sql(as_user(ALICE, "select api.record_my_agent_activity('mcp:never-registered','tool_call','research','x')"), expect_failure=True)
    sql(as_user(ALICE, "select api.upsert_my_session_agent('mcp:valid-session','gemini')"))
    assert "check constraint" in sql(as_user(ALICE, "select api.record_my_agent_activity('mcp:valid-session','tool_call','research','bad tool name!')"), expect_failure=True)
    assert "invalid work reference" in sql(as_user(ALICE, "select api.upsert_my_session_agent('mcp:valid-session','gemini',null,'working','research','https://evil.example/x')"), expect_failure=True)
    assert "permission denied" in sql("set role anon; select * from api.my_agent_activity_events(now())", expect_failure=True)
    assert "permission denied" in sql(as_user(ALICE, "select count(*) from core.agent_activity_events"), expect_failure=True)


def test_activity_manifest_is_wired_and_unpinned():
    config_map, job = list(yaml.safe_load_all(ACTIVITY_MANIFEST.read_text()))
    assert config_map["metadata"]["name"] == job["metadata"]["name"]
    pod = job["spec"]["template"]["spec"]
    assert "nodeSelector" not in pod and "affinity" not in pod
    resources = yaml.safe_load((ROOT / "operations/supabase-identity/kustomization.yaml").read_text())["resources"]
    assert resources.index("agent-activity-ledger.yaml") > resources.index("codex-session-presence.yaml")
