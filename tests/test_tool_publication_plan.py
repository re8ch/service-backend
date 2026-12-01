import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_tenant_runtime_state import runtime_database

ROOT=Path(__file__).resolve().parents[1]
COMPONENT=ROOT/'clusters/re8ch/components/ai-operations'
sys.path.insert(0,str(COMPONENT))
import tool_publication as publication

SUBJECT='00000000-0000-0000-0000-000000000001'
DEFINITION={'toolRef':'tool://8iops/stalwart-agent-tools','providerAudience':'re8ch-tenant-tool',
            'allowedScopes':['mail.send'],'sourceRevision':'git:'+'a'*40,'artifactDigest':'sha256:'+'b'*64}

@pytest.fixture
def database(runtime_database):
 sql=runtime_database
 for filename in ('tool-publication-authority.sql','tool-publication-plan-v1.sql'):
  sql((ROOT/'operations/supabase-billing'/filename).read_text())
 def call(action='plan',definition=None,version=0,plan_hash='',key='publication-key-0001',subject=SUBJECT,owner='re8ch'):
  definition=DEFINITION if definition is None else definition
  return json.loads(sql(f"select bifurcate_api.plan_apply_tool_publication('{action}','{subject}','{owner}','{json.dumps(definition)}',{version},'{plan_hash}','{key}')"))
 return sql,call

def test_publish_is_cas_idempotent_and_does_not_install(database):
 sql,call=database
 plan=call()
 assert sql('select count(*) from bifurcate.tool_publications')=='0'
 result=call('apply',plan_hash=plan['planHash'])
 assert result['state']=='published' and result['ownerOrgRef']=='re8ch'
 assert result['installationState']=='uninstalled' and result['credentialMaterialReturned'] is False
 assert call('apply',plan_hash=plan['planHash'])==result
 assert sql('select count(*) from bifurcate.tool_revisions')=='1'
 for table in ('tool_audiences','tool_installations','tool_bindings','ready_tool_bindings'):
  assert sql('select count(*) from bifurcate.'+table)=='0'
 with pytest.raises(AssertionError,match='version conflict'):call()
 newplan=call(version=1)
 call('apply',version=1,plan_hash=newplan['planHash'],key='publication-key-0002')
 assert call('apply',plan_hash=plan['planHash'])==result
 assert sql('select max(revision_number) from bifurcate.tool_revisions')=='2'

def test_plan_actor_owner_and_definition_boundaries(database):
 sql,call=database
 plan=call()
 with pytest.raises(AssertionError,match='exact plan'):call('apply',plan_hash=plan['planHash'],owner='other')
 with pytest.raises(AssertionError,match='exact plan'):call('apply',plan_hash=plan['planHash'],subject='00000000-0000-0000-0000-000000000002')
 with pytest.raises(AssertionError,match='invalid publication'):call(owner='admin')
 for change in ({'providerAudience':'attacker'},{'sourceRevision':None},{'artifactDigest':'latest'},
                {'allowedScopes':['admin.reset']},{'allowedScopes':['mail.send','mail.send']},{'password':'forbidden'}):
  with pytest.raises(AssertionError):call(definition=DEFINITION|change)
 assert sql('select count(*) from bifurcate.tool_publications')=='0'
 assert sql("select has_function_privilege('public','bifurcate_api.plan_apply_tool_publication(text,uuid,text,jsonb,bigint,text,text)','execute')")=='f'

def test_idempotency_conflict_and_suspended_publication(database):
 sql,call=database
 plan=call();call('apply',plan_hash=plan['planHash'])
 nextplan=call(version=1)
 with pytest.raises(AssertionError,match='idempotency conflict'):call('apply',version=1,plan_hash=nextplan['planHash'])
 sql("update bifurcate.tool_publications set lifecycle='suspended'")
 with pytest.raises(AssertionError,match='lifecycle'):call(version=1)

def test_identity_gateway_rejects_caller_owner_and_viewer(monkeypatch):
 authority=SimpleNamespace(binding_authority_url='http://billing/rpc/resolve_tool_invocation',binding_authority_token='internal',identity_user_url='user',identity_contexts_url='contexts')
 calls=[]
 def remote(url,**kwargs):
  calls.append(url)
  if url=='user':return {'id':SUBJECT}
  if url=='contexts':return [{'tenant_ref':'re8ch','tenant_role':'viewer','is_active':True}]
  raise AssertionError('must not call mutation authority')
 monkeypatch.setattr(publication,'_json_request',remote)
 request={'action':'plan','subjectToken':'normal-session','definition':DEFINITION,'expectedVersion':0}
 with pytest.raises(ValueError):publication.plan_apply(authority,request|{'ownerOrgRef':'attacker'})
 assert calls==[]
 with pytest.raises(PermissionError):publication.plan_apply(authority,request)
 assert calls==['user','contexts']

def test_gateway_passes_verified_subject_owner_and_returns_only_metadata(monkeypatch):
 authority=SimpleNamespace(binding_authority_url='http://billing/rpc/resolve_tool_invocation',binding_authority_token='internal',identity_user_url='user',identity_contexts_url='contexts')
 def remote(url,**kwargs):
  if url=='user':return {'id':SUBJECT}
  if url=='contexts':return [{'tenant_ref':'re8ch','tenant_role':'operator','is_active':True}]
  assert url=='http://billing/rpc/plan_apply_tool_publication'
  assert kwargs['body']['p_verified_subject']==SUBJECT and kwargs['body']['p_active_org_ref']=='re8ch'
  return {'state':'planned','ownerOrgRef':'re8ch','publicationRef':'toolpub_x','revisionRef':'toolrev_x',
          'definitionSha256':'c'*64,'planHash':'d'*64,'expectedVersion':0,'version':1,
          'installationState':'uninstalled','credentialMaterialReturned':False}
 monkeypatch.setattr(publication,'_json_request',remote)
 assert publication.plan_apply(authority,{'action':'plan','subjectToken':'normal-session','definition':DEFINITION,'expectedVersion':0})['ownerOrgRef']=='re8ch'
