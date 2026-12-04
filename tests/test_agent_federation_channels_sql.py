"""Exercise Agent Federation bulletin, claims and child-run contracts."""

import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[1]
PRESENCE = ROOT / "operations/supabase-identity/agent-town-presence.yaml"
FEDERATION = ROOT / "operations/supabase-identity/agent-federation-channels.yaml"
DISPATCH = ROOT / "operations/supabase-identity/agent-federation-dispatch.yaml"
ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"
TASK = "github:re8ch/service-backend:3860"


@pytest.fixture
def postgres(tmp_path):
    if not all(shutil.which(name) for name in ("initdb", "pg_ctl", "psql")):
        pytest.skip("local PostgreSQL binaries unavailable")
    data = tmp_path / "data"
    socket = Path(tempfile.mkdtemp(prefix="agent-federation-pg-", dir="/tmp"))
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
def federation_db(postgres):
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
      insert into core.organizations values ('re8ch','active'),('other','active');
      insert into core.organization_members values
        ('re8ch','{ALICE}','active','member'),('other','{BOB}','active','member');
      insert into core.user_active_organizations values ('{ALICE}','re8ch'),('{BOB}','other');
    """)
    presence, _ = list(yaml.safe_load_all(PRESENCE.read_text()))
    federation, job = list(yaml.safe_load_all(FEDERATION.read_text()))
    postgres(presence["data"]["migration.sql"])
    postgres(federation["data"]["migration.sql"])
    dispatch, _ = list(yaml.safe_load_all(DISPATCH.read_text()))
    postgres(dispatch["data"]["migration.sql"])
    return postgres, federation, job


def publish(sql, *, event="github-delivery-0001", title="Durable federation channels"):
    return sql(f"""
      set role service_role;
      select api.publish_agent_channel_task(
        're8ch-github-enterprise','{event}','{TASK}','github-enterprise',
        're8ch/service-backend',3860,'https://github.com/re8ch/service-backend/issues/3860',
        '{title}','Build the durable bulletin and claim contract','high',
        '["agent-federation","platform"]','2026-12-02T00:00:00Z');
    """)


def test_github_announcement_is_idempotent_and_member_scoped(federation_db):
    sql, _, _ = federation_db
    publish(sql)
    assert sql("select count(*) from core.agent_channel_tasks") == "1"
    assert "claimRevision" in publish(sql)
    assert sql(f"set role authenticated; set request.jwt.claim.sub='{ALICE}'; select task_ref from api.my_agent_bulletin(null)") == TASK
    assert sql(f"set role authenticated; set request.jwt.claim.sub='{BOB}'; select count(*) from api.my_agent_bulletin(null)") == "0"
    assert "permission denied" in sql("set role anon; select * from api.my_agent_bulletin(null)", expect_failure=True)
    error = sql(f"""
      set role service_role; select api.publish_agent_channel_task(
        're8ch-github-enterprise','github-delivery-0001','{TASK}','github-enterprise',
        're8ch/service-backend',3860,'https://github.com/re8ch/service-backend/issues/3860',
        'Changed title','Build the durable bulletin and claim contract','high','[]',now())
    """, expect_failure=True)
    assert "already bound to different content" in error


def test_claim_is_exclusive_and_expired_body_can_be_replaced(federation_db):
    sql, _, _ = federation_db
    publish(sql)
    first = sql(f"set role service_role; select api.claim_agent_channel_task('centurion-aurora','{TASK}','claim-aurora-0001',900)")
    assert '"claimedBy": "centurion-aurora"' in first
    error = sql(f"set role service_role; select api.claim_agent_channel_task('centurion-pulsar','{TASK}','claim-pulsar-0001',900)", expect_failure=True)
    assert "claimed by another agent" in error
    sql(f"update core.agent_channel_tasks set claim_expires_at=now()-interval '1 second' where task_ref='{TASK}'")
    second = sql(f"set role service_role; select api.claim_agent_channel_task('centurion-pulsar','{TASK}','claim-pulsar-0002',900)")
    assert '"claimedBy": "centurion-pulsar"' in second
    assert sql(f"select claim_revision from core.agent_channel_tasks where task_ref='{TASK}'") == "2"


def test_expired_body_cannot_advance_task(federation_db):
    sql, _, _ = federation_db
    publish(sql)
    sql(f"set role service_role; select api.claim_agent_channel_task('centurion-aurora','{TASK}','claim-aurora-expiry',900)")
    sql(f"update core.agent_channel_tasks set claim_expires_at=now()-interval '1 second' where task_ref='{TASK}'")
    error = sql(f"""
      set role service_role; select api.transition_agent_channel_task(
        'centurion-aurora','{TASK}','start-after-expiry','start',1,'[]')
    """, expect_failure=True)
    assert "does not hold this task" in error


def test_parent_agent_can_schedule_and_track_elastic_child_runs(federation_db):
    sql, _, _ = federation_db
    publish(sql)
    sql(f"set role service_role; select api.claim_agent_channel_task('centurion-aurora','{TASK}','claim-aurora-0002',900)")
    started = sql(f"""
      set role service_role; select api.transition_agent_channel_task(
        'centurion-aurora','{TASK}','start-aurora-0001','start',1,'[]')
    """)
    assert '"state": "in_progress"' in started
    child = sql(f"""
      set role service_role; select api.register_agent_child_run(
        'centurion-aurora','{TASK}','arc:run:3860:1','child-register-0001',
        'arc-copilot','centurion-nebula','github-actions://run/123')
    """)
    assert '"executorKind": "arc-copilot"' in child
    running = sql("""
      set role service_role; select api.transition_agent_child_run(
        'centurion-aurora','arc:run:3860:1','child-running-0001','running',0,'[]')
    """)
    assert '"state": "running"' in running
    done = sql("""
      set role service_role; select api.transition_agent_child_run(
        'centurion-aurora','arc:run:3860:1','child-done-0001','succeeded',1,
        '["https://github.com/re8ch/service-backend/actions/runs/123"]')
    """)
    assert '"state": "succeeded"' in done
    assert sql("select revision from core.agent_child_runs where run_ref='arc:run:3860:1'") == "2"


def test_cross_tenant_agent_cannot_claim_or_become_child(federation_db):
    sql, _, _ = federation_db
    publish(sql)
    sql("insert into core.agent_identities(agent_ref,tenant_ref,display_name,role_title) values ('other-agent','other','Other','Worker')")
    claim_error = sql(f"set role service_role; select api.claim_agent_channel_task('other-agent','{TASK}','claim-other-0001',900)", expect_failure=True)
    assert "unavailable to this agent" in claim_error
    sql(f"set role service_role; select api.claim_agent_channel_task('centurion-aurora','{TASK}','claim-aurora-0003',900)")
    child_error = sql(f"""
      set role service_role; select api.register_agent_child_run(
        'centurion-aurora','{TASK}','cube:run:3860:1','child-register-0002',
        'cube-sandbox','other-agent','cube://sandbox/1')
    """, expect_failure=True)
    assert "tenant mismatch" in child_error


def test_dispatcher_atomically_claims_and_binds_external_execution(federation_db):
    sql, _, _ = federation_db
    publish(sql)
    sql(f"set role service_role; select api.claim_agent_channel_task('centurion-aurora','{TASK}','claim-dispatch-0001',900)")
    sql(f"""
      set role service_role; select api.register_agent_child_run(
        'centurion-aurora','{TASK}','arc:run:3860:dispatch','child-dispatch-0001',
        'arc-copilot',null,null)
    """)
    claim = sql("set role service_role; select * from api.claim_agent_child_dispatch('dispatcher-test',1,120)")
    assert '"runRef": "arc:run:3860:dispatch"' in claim
    token = sql("select dispatch_token from core.agent_child_runs where run_ref='arc:run:3860:dispatch'")
    updated = sql(f"""
      set role service_role; select api.update_agent_child_dispatch(
        'dispatcher-test','arc:run:3860:dispatch','{token}','running',
        'github-actions://re8ch/service-backend/run/123',
        '["https://github.com/re8ch/service-backend/actions/runs/123"]')
    """)
    assert '"state": "running"' in updated
    assert sql("select dispatch_owner is null from core.agent_child_runs where run_ref='arc:run:3860:dispatch'") == "t"


def test_parent_agent_can_resume_from_child_run_projection(federation_db):
    sql, _, _ = federation_db
    publish(sql)
    sql(f"set role service_role; select api.claim_agent_channel_task('centurion-aurora','{TASK}','claim-projection-0001',900)")
    sql(f"""set role service_role; select api.register_agent_child_run(
      'centurion-aurora','{TASK}','arc:run:3860:projection','child-projection-0001',
      'arc-copilot',null,null)""")
    projected = sql(f"set role service_role; select * from api.agent_child_runs_for_agent('centurion-aurora','{TASK}')")
    assert '\"runRef\": \"arc:run:3860:projection\"' in projected
    assert "limit 100" in DISPATCH.read_text().lower()
    assert "permission denied" in sql(
        f"set role authenticated; select * from api.agent_child_runs_for_agent('centurion-aurora','{TASK}')",
        expect_failure=True)


def test_manifest_and_delivery_permissions_are_wired():
    config_map, job = list(yaml.safe_load_all(FEDERATION.read_text()))
    assert config_map["metadata"]["name"] == job["metadata"]["name"]
    pod = job["spec"]["template"]["spec"]
    assert "nodeSelector" not in pod and pod["automountServiceAccountToken"] is False
    kustomization = yaml.safe_load((ROOT / "operations/supabase-identity/kustomization.yaml").read_text())
    assert "agent-federation-channels.yaml" in kustomization["resources"]
    access = yaml.safe_load((ROOT / "operations/releases/platform-root-seed/identity-access-supabase-identity-executor-access.yaml").read_text())
    names = {name for rule in access["rules"] for name in rule.get("resourceNames", [])}
    assert "supabase-agent-federation-channels-v1" in names
    assert "supabase-agent-federation-dispatch-v1" in names
