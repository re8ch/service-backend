"""Synthetic-only enrollment boundary regressions; production evidence is never embedded."""
import copy
import importlib.util
import json
import os
from pathlib import Path
import uuid
import pytest

SPEC=importlib.util.spec_from_file_location('town_fifty',Path(__file__).parents[1]/'operations/agent-town/fifty/enrollment.py')
e=importlib.util.module_from_spec(SPEC);SPEC.loader.exec_module(e)

def inventory():
    rows=[]
    for i,r in enumerate(e.roster()['agents']):
        old=r.get('existingBinding') or {}
        rows.append({'agentRef':r['agentRef'],'userId':old.get('userId',str(uuid.uuid5(uuid.NAMESPACE_URL,'synthetic-user-'+str(i)))),
          'email':r['email'],'active':True,'emailConfirmed':True,
          'memberships':{org:{'active':True,'role':'admin'} for org in ('re8ch','admin')},
          'runtime':{'runtimeUID':old.get('runtimeUID',str(uuid.uuid5(uuid.NAMESPACE_URL,'synthetic-runtime-'+str(i)))),
                     'providerSandboxId':old.get('providerSandboxId','synthetic-provider-'+str(i)),
                     'ownerOrganizationRef':'re8ch','agentManaged':True,'generation':1,'evidenceDigest':'sha256:'+'a'*64}})
    return {'schemaVersion':1,'organizationRef':'re8ch','accounts':rows}

def read(tmp_path,value,mode=0o600):
    path=tmp_path/'inventory.json';path.write_text(json.dumps(value));path.chmod(mode)
    return e.private_inventory(path)

def test_fixed_roster_retains_ten_and_has_exact_four_groups_of_ten():
    r=e.roster();assert len(r['agents'])==50
    assert sum(x['retained'] for x in r['agents'])==10
    assert {x['handle'] for x in r['agents'] if x['group']=='geology'}==set('orogeny subduction volcanism seismicity faulting uplift folding karstification erosion sedimentation'.split())

def test_complete_candidate_requires_exact_reviewed_plan_and_never_claims_ready(tmp_path):
    data=read(tmp_path,inventory());plan=e.prepare(data)
    assert plan['preparedCount']==50 and plan['runtimeReady'] is False and plan['toolsVerified'] is False
    candidate=e.candidate(data,plan['planHash']);assert len(candidate['targets'])==50
    assert candidate['requiresSignedSourceReview'] is True and candidate['productionMutation'] is False
    with pytest.raises(e.Rejected):e.candidate(data,'sha256:'+'0'*64)

@pytest.mark.parametrize('kind',['missing','unconfirmed','inactive','no-re8ch','member-re8ch','no-admin','inactive-admin','missing-runtime'])
def test_missing_entitlements_or_custody_refuse_enrollment_candidate(tmp_path,kind):
    data=inventory();row=data['accounts'][-1]
    if kind=='missing':data['accounts'].pop()
    elif kind=='unconfirmed':row['emailConfirmed']=False
    elif kind=='inactive':row['active']=False
    elif kind=='no-re8ch':row['memberships'].pop('re8ch')
    elif kind=='member-re8ch':row['memberships']['re8ch']['role']='member'
    elif kind=='no-admin':row['memberships'].pop('admin')
    elif kind=='inactive-admin':row['memberships']['admin']['active']=False
    else:row['runtime']=None
    data=read(tmp_path,data);plan=e.prepare(data)
    assert plan['preparedCount']==49 and plan['agents'][-1]['blocking']
    with pytest.raises(e.Rejected):e.candidate(data,plan['planHash'])

@pytest.mark.parametrize('kind',['user','runtime','provider','agent','extra-account','wrong-email','wrong-owner','unmanaged','credential','duplicate-org','old-user-drift','old-runtime-drift'])
def test_collision_scope_and_credential_injection_fail_closed(tmp_path,kind):
    data=inventory();first=data['accounts'][0];last=data['accounts'][-1]
    if kind=='user':last['userId']=first['userId']
    elif kind=='runtime':last['runtime']['runtimeUID']=first['runtime']['runtimeUID']
    elif kind=='provider':last['runtime']['providerSandboxId']=first['runtime']['providerSandboxId']
    elif kind=='agent':last['agentRef']=first['agentRef']
    elif kind=='extra-account':data['accounts'].append(copy.deepcopy(last))
    elif kind=='wrong-email':last['email']='caller@example.test'
    elif kind=='wrong-owner':last['runtime']['ownerOrganizationRef']='other'
    elif kind=='unmanaged':last['runtime']['agentManaged']=False
    elif kind=='credential':last['apiKey']='synthetic-forbidden-value'
    elif kind=='duplicate-org':last['memberships']['other']={'active':True,'role':'admin'}
    elif kind=='old-user-drift':first['userId']=str(uuid.uuid4())
    else:first['runtime']['runtimeUID']=str(uuid.uuid4())
    with pytest.raises(e.Rejected):read(tmp_path,data)

@pytest.mark.parametrize('mode',[0o644,0o640,0o400])
def test_inventory_must_be_private_regular_owned_file(tmp_path,mode):
    with pytest.raises(e.Rejected):read(tmp_path,inventory(),mode)

def test_inventory_symlink_and_output_overwrite_are_refused(tmp_path):
    real=tmp_path/'real';real.write_text(json.dumps(inventory()));real.chmod(0o600)
    link=tmp_path/'link';link.symlink_to(real)
    with pytest.raises(OSError):e.private_inventory(link)
    output=tmp_path/'result';e.write_private(output,{'proof':'synthetic'})
    assert output.stat().st_mode&0o777==0o600
    with pytest.raises(FileExistsError):e.write_private(output,{'other':True})
