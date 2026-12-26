import copy
import json
import os
import subprocess
from pathlib import Path
import pytest
from test_authentication_config_handoff import Fake,base,daemonset
import authentication_config_handoff as h
import platform_root_initial as initial
from unified_bundle import digest,validate_schema


def admission():
    b=base();b.update(profile=h.IMMUTABLE_PROFILE,approvalRef='issue://re8ch/service-backend/4472',inventory=[h.CM_ID,'core/ConfigMap/'+h.NAMESPACE+'/'+h.profile_state(h.IMMUTABLE_PROFILE)])
    return b


def fake(monkeypatch):
    monkeypatch.setattr(h,'STATE',h.profile_state(h.IMMUTABLE_PROFILE))
    e=Fake();cm=e.live[h.NAME];cm['metadata'].update(uid=h.IMMUTABLE_CM_UID)
    cm['metadata']['annotations'][h.ANNOTATION]='43f67d208cca6e60566d85aa1349817c82f57335'
    cm['data'][h.KEY]=h.desired_object()['data'][h.KEY].replace(h.IMMUTABLE_NEW_SUB,h.IMMUTABLE_OLD_SUB)
    fields={'f:data':{'f:'+h.KEY:{}},'f:metadata':{'f:annotations':{'f:'+h.ANNOTATION:{}}}}
    cm['metadata']['managedFields']=[{'manager':h.MANAGER,'operation':op,'apiVersion':'v1','fieldsType':'FieldsV1','fieldsV1':copy.deepcopy(fields)} for op in ('Apply','Update')]
    return e


def test_only_five_exact_subject_literals_change_and_every_other_byte_is_preserved():
    h.validate_immutable_source();text=h.desired_object()['data'][h.KEY]
    assert text.count(h.IMMUTABLE_NEW_SUB)==5
    assert digest(text.replace(h.IMMUTABLE_NEW_SUB,h.IMMUTABLE_OLD_SUB).encode())==h.IMMUTABLE_BASELINE
    assert h.IMMUTABLE_NEW_SUB=='repo:8iops@334604670/agent-gitops@1435935941:environment:re8ch-agent-town'
    validate_schema(initial.contract(h.IMMUTABLE_PROFILE),'release-contract.schema.json')


def test_exact_baseline_cas_and_lost_response_recovery_without_second_patch(monkeypatch,tmp_path):
    e=fake(monkeypatch);p=h.prepare(e,admission(),'b'*40,h.IMMUTABLE_PROFILE)
    assert p['authenticationHandoff']['oldDataDigest']==h.IMMUTABLE_BASELINE
    e.lose_patch=True
    with pytest.raises(RuntimeError,match='lost authentication'):h.execute(e,p,initial.contract(h.IMMUTABLE_PROFILE),tmp_path,h.IMMUTABLE_PROFILE)
    recovered=h.prepare(e,admission(),'b'*40,h.IMMUTABLE_PROFILE)
    assert recovered==p
    result=h.execute(e,recovered,initial.contract(h.IMMUTABLE_PROFILE),tmp_path,h.IMMUTABLE_PROFILE)
    assert result['outcome']=='authentication-fields-handed-off'
    assert e.writes.count('authentication-patch')==1


@pytest.mark.parametrize('change',['data','uid','revision','owner'])
def test_wrong_baseline_or_identity_rejected_before_write(monkeypatch,change):
    e=fake(monkeypatch);cm=e.live[h.NAME]
    if change=='data':cm['data'][h.KEY]+='\n'
    elif change=='uid':cm['metadata']['uid']='replaced'
    elif change=='revision':cm['metadata']['annotations'][h.ANNOTATION]='unknown'
    else:cm['metadata']['managedFields'][0]['manager']='unknown'
    with pytest.raises(ValueError):h.prepare(e,admission(),'b'*40,h.IMMUTABLE_PROFILE)
    assert not e.writes


def test_other_claim_or_source_change_is_not_allowed(monkeypatch):
    desired=h.desired_object();desired['data'][h.KEY]=desired['data'][h.KEY].replace("claims.repository_visibility == 'public'","true",1)
    monkeypatch.setattr(h,'desired_object',lambda:desired)
    with pytest.raises(ValueError,match='only the five'):h.validate_immutable_source()


def test_real_api_dual_owner_cas_and_exact_source_update(monkeypatch,tmp_path):
    cfg=os.getenv('AUTH_CONFIG_HANDOFF_TEST_KUBECONFIG') or os.getenv('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not cfg:pytest.skip('requires explicit isolated loopback API')
    v=json.loads(subprocess.check_output(['kubectl','--kubeconfig',cfg,'config','view','--minify','-o','json']))
    assert v['current-context'] in {'kind-auth-config-handoff-4459','kind-codex-4140-handoff'}
    assert v['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    class Local:
        writes=0
        def command(self,argv,stdin=None,timeout=60):
            assert '--force-conflicts' not in argv
            if argv[1:4]==['patch','configmap',h.NAME] and '--dry-run=server' not in argv:self.writes+=1
            return subprocess.run(['kubectl','--kubeconfig',cfg,*argv[1:]],input=stdin,text=True,capture_output=True,check=True,timeout=timeout)
    e=Local();owned=[];state=h.profile_state(h.IMMUTABLE_PROFILE)
    ds={'apiVersion':'apps/v1','kind':'DaemonSet','metadata':{'name':h.DAEMONSET,'namespace':h.NAMESPACE},'spec':{'selector':{'matchLabels':{'fixture':'immutable-oidc'}},'template':{'metadata':{'labels':{'fixture':'immutable-oidc'}},'spec':{'nodeSelector':{'codex-isolated-fixture':'never-schedule'},'containers':[{'name':'fixture','image':'registry.k8s.io/pause:3.10'}]}}}}
    monkeypatch.setattr(h,'desired_daemonset',lambda:copy.deepcopy(ds))
    cm=h.desired_object();cm['data'][h.KEY]=cm['data'][h.KEY].replace(h.IMMUTABLE_NEW_SUB,h.IMMUTABLE_OLD_SUB);cm['metadata']['annotations']={h.ANNOTATION:'43f67d208cca6e60566d85aa1349817c82f57335','fixture':'preserved'}
    try:
        for kind,name in [('configmap',h.NAME),('daemonset',h.DAEMONSET),('configmap',state)]:
            assert not e.command(['kubectl','get',kind,name,'-n',h.NAMESPACE,'--ignore-not-found','-o','name']).stdout
        for d in [cm,ds]:
            e.command(['kubectl','create','--field-manager='+h.MANAGER,'-f','-'],stdin=json.dumps(d));owned.append((d['kind'],d['metadata']['name']))
        e.command(['kubectl','apply','--server-side','--field-manager='+h.MANAGER,'-f','-'],stdin=json.dumps(cm))
        live=h.read(e,'configmap',h.NAME);monkeypatch.setattr(h,'IMMUTABLE_CM_UID',live['metadata']['uid'])
        assert h.owners(live)==h.expected_old_owners(h.IMMUTABLE_PROFILE)
        p=h.prepare(e,admission(),'b'*40,h.IMMUTABLE_PROFILE)
        # A stale RV is rejected by the API before any authentication update.
        stale=copy.deepcopy(p['authenticationHandoff']);stale['resourceVersion']='0'
        with pytest.raises(ValueError,match='stale'):h.patch(live,stale,'b'*40)
        result=h.execute(e,p,initial.contract(h.IMMUTABLE_PROFILE),tmp_path,h.IMMUTABLE_PROFILE);owned.append(('configmap',state))
        assert result['outcome']=='authentication-fields-handed-off' and e.writes==1
        assert h.read(e,'configmap',h.NAME)['metadata']['annotations']['fixture']=='preserved'
        assert h.read(e,'configmap',h.NAME)['data'][h.KEY]==h.desired_object()['data'][h.KEY]
        assert h.prepare(e,admission(),'b'*40,h.IMMUTABLE_PROFILE)==p
        h.execute(e,p,initial.contract(h.IMMUTABLE_PROFILE),tmp_path,h.IMMUTABLE_PROFILE)
        assert e.writes==1
    finally:
        # The fixed journal is ours only after this test created it.
        if (tmp_path/'in-flight.json').exists() and ('configmap',state) not in owned:owned.append(('configmap',state))
        for kind,name in reversed(owned):e.command(['kubectl','delete',kind,name,'-n',h.NAMESPACE,'--ignore-not-found','--wait=false'])
