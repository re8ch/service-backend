import json
from pathlib import Path

import pytest
from test_tenant_runtime_state import runtime_database

ROOT = Path(__file__).resolve().parents[1]
SUBJECT = "00000000-0000-0000-0000-000000000001"
REF = "collaboration://" + "1" * 32


@pytest.fixture
def authority(runtime_database):
    sql = runtime_database
    for name in ("tenant-runtime-collaboration-workload-v1.sql",
                 "tenant-runtime-collaboration-provider-credential-v1.sql",
                 "tool-publication-authority.sql", "collaboration-invocation-authority-v1.sql"):
        sql((ROOT / "operations/supabase-billing" / name).read_text())
    sql(f"""
      insert into tenant_runtime.collaboration_connections
      (ref,tenant,subject,request_hash,scopes,state,expires,provider_credential_ref)
      values('{REF}','consumer','{SUBJECT}','hash','["mail.send","mail.read"]','Ready',4102444800,
      'credential://stalwart/consumer/{'2'*32}');
    """)
    def publish(suffix, owner="publisher"):
        sql(f"""
          insert into bifurcate.tool_publications(publication_ref,owner_org_ref,slug,display_name,lifecycle,created_by_subject)
          values('toolpub_aaaaaaaa{suffix}','{owner}','mail{suffix}','Mail','published','{SUBJECT}');
          insert into bifurcate.tool_revisions(revision_ref,publication_ref,revision_number,definition,definition_sha256,lifecycle,created_by_subject)
          values('toolrev_{suffix*32}','toolpub_aaaaaaaa{suffix}',1,
          '{{"toolRef":"tool://publisher/mail","providerAudience":"mail-provider","allowedScopes":["mail.send","mail.read"]}}',
          '{suffix*64}','published','{SUBJECT}');
          insert into bifurcate.tool_audiences(audience_ref,publication_ref,target_org_ref,audience_kind,state,requested_by_subject,approved_by_subject,approved_at)
          values('toolaud_{suffix*32}','toolpub_aaaaaaaa{suffix}','consumer','organization','active','{SUBJECT}','{SUBJECT}',now());
          insert into bifurcate.tool_installations(installation_ref,audience_ref,publication_ref,installed_org_ref,revision_ref,state,installed_by_subject,installed_at)
          values('toolins_{suffix*32}','toolaud_{suffix*32}','toolpub_aaaaaaaa{suffix}','consumer','toolrev_{suffix*32}','installed','{SUBJECT}',now());
          insert into bifurcate.tool_bindings(binding_ref,installation_ref,owner_org_ref,service_instance_ref,service_binding_ref,provider_kind,state,ready_at)
          values('toolbind_{suffix*32}','toolins_{suffix*32}','consumer','instance','binding','stalwart','ready',now());
        """)
    publish("a")
    def resolve(subject=SUBJECT, tenant="consumer", tool="tool://publisher/mail", scopes='["mail.send"]'):
        return sql(f"select row_to_json(r) from bifurcate_api.resolve_collaboration_invocation('{REF}','{tenant}','{subject}','{tool}','{scopes}') r")
    return sql, resolve, publish


def test_metadata_only_and_workload_subject(authority):
    sql, resolve, _ = authority
    result = json.loads(resolve())
    assert result["owner_org_ref"] == "publisher" and result["provider_audience"] == "mail-provider"
    assert result["allowed_scopes"] == ["mail.send"] and result["max_ttl_seconds"] == 300
    assert set(result) == {"binding_ref","tool_ref","active_org_ref","owner_org_ref","provider_audience","allowed_scopes","max_ttl_seconds"}
    sql(f"update tenant_runtime.collaboration_connections set subject='original-owner',workload_subject='{SUBJECT}'")
    assert resolve()
    assert sql("select has_function_privilege('public','bifurcate_api.resolve_collaboration_invocation(text,text,uuid,text,jsonb)','execute')") == "f"


@pytest.mark.parametrize("mutation", [
    "state='Revoked'", "expires=extract(epoch from now())::bigint-1",
    "tenant='other'", "subject='00000000-0000-0000-0000-000000000002'",
    "provider_credential_ref=''", "provider_credential_ref='credential://stalwart/other/"+"2"*32+"'",
    "scopes='not-json'", "scopes='{}'", "scopes='[\"mail.read\"]'",
])
def test_connection_boundary(authority, mutation):
    sql, resolve, _ = authority
    sql("update tenant_runtime.collaboration_connections set " + mutation)
    assert resolve() == ""


def test_publication_boundary_and_ambiguous_provider(authority):
    sql, resolve, publish = authority
    assert resolve(tenant="other") == ""
    assert resolve(tool="tool://attacker/mail") == ""
    for scopes in ('[]','["admin.reset"]','["mail.send","mail.send"]','[1]'):
        assert resolve(scopes=scopes) == ""
    sql("update bifurcate.tool_publications set lifecycle='suspended'")
    assert resolve() == ""
    sql("update bifurcate.tool_publications set lifecycle='published'")
    publish("b", owner="otherpublisher")
    assert resolve() == ""


def test_provider_metadata_invalid_or_not_ready_fails_closed(authority):
    sql, resolve, _ = authority
    sql("update bifurcate.tool_bindings set state='failed'")
    assert resolve() == ""
    sql("update bifurcate.tool_bindings set state='ready'")
    sql("update bifurcate.tool_bindings set provider_kind='other'")
    assert resolve() == ""
    sql("update bifurcate.tool_bindings set provider_kind='stalwart'")
    sql("update bifurcate.tool_audiences set state='revoked',revoked_at=now()")
    assert resolve() == ""


def test_short_connection_expiry_caps_invocation(authority):
    sql, resolve, _ = authority
    sql("update tenant_runtime.collaboration_connections set expires=extract(epoch from now())::bigint+10")
    assert 1 <= json.loads(resolve())["max_ttl_seconds"] <= 10
