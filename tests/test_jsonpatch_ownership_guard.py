import copy
import json
import os
import subprocess
import sys
from pathlib import Path
import pytest
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
from network_ownership import guard_kubectl,NetworkProductOwned,ANNOTATION
from ssa_executor import Executor,Rejected


def live():
    return {'apiVersion':'v1','kind':'ConfigMap','metadata':{'name':'plain','namespace':'fixture','uid':'fixture-uid','resourceVersion':'1','annotations':{'gitops.re8ch.com/revision':'old'}},'data':{'value':'before'}}


def args(patch):return ['patch','configmap','plain','-n','fixture','--type=json','-p',json.dumps(patch)]


@pytest.mark.parametrize('path',['','/','/metadata','/Metadata','/metadata/annotations','/metadata/labels','/metadata/managedFields','/metadata/managedFields/0/manager','/metadata/ownerReferences','/metadata/ownerReferences/0/uid','/metadata/annotations/infra.pillars.io~1installation','/metadata/labels/infra.pillars.io~1installation','/metadata/annotations/infra.pillars.io~1installation/nested','/metadata/annotations/infra.pillars.io/installation/nested','/metadata/annotations/delivery.re8ch.com~1release-id','/metadata/labels/delivery.re8ch.com~1release-id','/metadata/annotations/bad~2escape'])
@pytest.mark.parametrize('operation',['add','replace','remove'])
def test_ownership_paths_and_parents_are_rejected(path,operation):
    with pytest.raises(NetworkProductOwned):guard_kubectl(args([{'op':operation,'path':path,'value':{}}]),None,lambda *a:json.dumps(live()))


@pytest.mark.parametrize('op',['move','copy','unknown'])
def test_copy_move_and_unknown_operations_cannot_bypass_ownership(op):
    with pytest.raises(NetworkProductOwned):guard_kubectl(args([{'op':op,'from':'/data','path':'/metadata'}]),None,lambda *a:json.dumps(live()))


def test_inline_and_regular_file_share_the_same_checks(tmp_path):
    safe=[{'op':'test','path':'/metadata/uid','value':'fixture-uid'},{'op':'replace','path':'/data/value','value':'after'},{'op':'replace','path':'/metadata/annotations/gitops.re8ch.com~1revision','value':'reviewed'}]
    guard_kubectl(args(safe),None,lambda *a:json.dumps(live()))
    path=tmp_path/'patch.json';path.write_text(json.dumps(safe));path.chmod(0o600)
    file_args=args(safe)[:-2]+['--patch-file',str(path)]
    guard_kubectl(file_args,None,lambda *a:json.dumps(live()))
    path.write_text(json.dumps([{'op':'replace','path':'/metadata','value':{}}]))
    with pytest.raises(NetworkProductOwned):guard_kubectl(file_args,None,lambda *a:json.dumps(live()))
    path.write_text(json.dumps({'metadata':{'labels':{ANNOTATION:'product'}}}))
    with pytest.raises(NetworkProductOwned):guard_kubectl(['patch','configmap','plain','--type=merge','--patch-file',str(path)],None,lambda *a:json.dumps(live()))


@pytest.mark.parametrize('body',['','{}','[]'])
def test_missing_or_invalid_target_identity_fails_closed(body):
    with pytest.raises(ValueError):guard_kubectl(args([{'op':'replace','path':'/data/value','value':'after'}]),None,lambda *a:body)


def test_duplicate_patch_keys_and_ambiguous_sources_are_rejected(tmp_path):
    command=args([]);command[-1]='[{"op":"add","path":"/metadata","path":"/data/value","value":"x"}]'
    with pytest.raises(NetworkProductOwned):guard_kubectl(command,None,lambda *a:json.dumps(live()))
    with pytest.raises(NetworkProductOwned):guard_kubectl(args([])+['--patch-file','unused'],None,lambda *a:json.dumps(live()))
    path=tmp_path/'real';path.write_text('[]');link=tmp_path/'link';link.symlink_to(path)
    with pytest.raises(NetworkProductOwned):guard_kubectl(['patch','configmap','plain','--type=json','--patch-file',str(link)],None,lambda *a:json.dumps(live()))


def test_label_only_and_ancestor_product_ownership_remain_denied():
    owned=live();owned['metadata']['labels']={ANNOTATION:'product'}
    with pytest.raises(NetworkProductOwned):guard_kubectl(args([{'op':'remove','path':'/metadata/labels/'+ANNOTATION.replace('/','~1')}]),None,lambda *a:json.dumps(owned))
    child=live();child['metadata']['ownerReferences']=[{'apiVersion':'apps/v1','kind':'Deployment','name':'parent','uid':'parent-uid'}]
    parent={'metadata':{'uid':'parent-uid','managedFields':[{'manager':'pillars-installer'}]}}
    def read(argv,body):return json.dumps(parent if argv[1]=='Deployment.apps' else child)
    with pytest.raises(NetworkProductOwned):guard_kubectl(args([{'op':'replace','path':'/data/value','value':'after'}]),None,read)


def test_real_shared_executor_allows_typed_patch_but_denies_takeover_before_dispatch(tmp_path):
    cfg=os.getenv('AUTH_CONFIG_HANDOFF_TEST_KUBECONFIG') or os.getenv('AUTH_HANDOFF_TEST_KUBECONFIG')
    if not cfg:pytest.skip('requires explicit isolated loopback API')
    base=['kubectl','--kubeconfig',cfg]
    config=json.loads(subprocess.check_output(base+['config','view','--minify','-o','json']))
    assert config['current-context'] in {'kind-auth-config-handoff-4459','kind-codex-4140-handoff'}
    assert config['clusters'][0]['cluster']['server'].startswith('https://127.0.0.1:')
    ns='jsonpatch-guard-4485';writes=[];fail_reads=False
    def raw(argv,stdin=None):return subprocess.run(base+argv,input=stdin,text=True,capture_output=True,check=True,timeout=30)
    def runner(argv,**kwargs):
        assert argv[0]=='kubectl'
        tail=argv[1:]
        if fail_reads and tail[:3]==['get','configmap','plain']:
            return subprocess.CompletedProcess(argv,1,'','injected target read failure')
        result=subprocess.run(base+tail,**kwargs)
        if tail[0]=='patch' and '--dry-run=server' not in tail and result.returncode==0:writes.append(tail)
        return result
    executor=Executor(runner=runner);executor.actions_kube_token=lambda:None
    assert executor.command.__func__ is Executor.command
    assert not raw(['get','namespace',ns,'--ignore-not-found','-o','name']).stdout
    raw(['create','namespace',ns])
    try:
        value=live();value['metadata'].update(namespace=ns);value['metadata'].pop('uid');value['metadata'].pop('resourceVersion')
        raw(['create','-f','-'],json.dumps(value))
        patch=[{'op':'replace','path':'/data/value','value':'inline'}]
        command=['kubectl','patch','configmap','plain','-n',ns,'--type=json','-p',json.dumps(patch),'-o','json']
        assert json.loads(executor.command(command).stdout)['data']['value']=='inline'
        path=tmp_path/'private-patch.json';path.write_text(json.dumps([{'op':'replace','path':'/data/value','value':'file'}]));path.chmod(0o600)
        assert json.loads(executor.command(command[:-4]+['--patch-file',str(path),'-o','json']).stdout)['data']['value']=='file'
        good=len(writes)
        for bad in ['/metadata','/metadata/annotations','/metadata/labels','/metadata/ownerReferences','/metadata/managedFields','/metadata/labels/infra.pillars.io~1installation','/metadata/annotations/infra.pillars.io~1installation/nested']:
            altered=copy.deepcopy(command);altered[altered.index('-p')+1]=json.dumps([{'op':'add','path':bad,'value':{}}])
            with pytest.raises(Rejected):executor.command(altered)
            assert len(writes)==good
        # Simulate the independent native writer only in this isolated fixture.
        raw(['label','configmap','plain','-n',ns,ANNOTATION+'=fixture'])
        with pytest.raises(Rejected):executor.command(command)
        assert len(writes)==good
        raw(['label','configmap','plain','-n',ns,ANNOTATION+'-'])
        fail_reads=True
        with pytest.raises(Rejected,match='injected target read failure'):executor.command(command)
        assert len(writes)==good
    finally:
        # Native fixture cleanup is separate from the guarded platform writer.
        raw(['delete','namespace',ns,'--wait=true','--timeout=45s'])


def test_network_profile_commits_the_exact_guard_and_rejects_old_shape(tmp_path):
    import yaml
    import platform_root_initial as initial
    from unified_bundle import digest,compile_bundle
    profile=initial.ACTIVATION_PROFILE;docs=initial.objects(profile)
    state=next(d for d in docs if d['metadata']['name']=='ssa-state-platform-root-'+profile)
    proof=json.loads(state['data']['executor-guard.json'])
    assert proof=={'policy':'typed-json-patch-ownership-v2','guardSourceDigest':digest((ROOT/'operations/releases/network_ownership.py').read_bytes())}
    # A pre-fix payload lacks this signed commitment and must not be replayed
    # with the corrected source, even when all resource identities are equal.
    legacy=copy.deepcopy(docs);next(d for d in legacy if d['metadata']['name']==state['metadata']['name']).pop('data')
    bundle,metadata=compile_bundle(initial.contract(profile),yaml.safe_dump_all(legacy,sort_keys=False).encode())
    (tmp_path/'release.bundle').write_bytes(bundle)
    (tmp_path/'bundle-metadata.json').write_text(json.dumps({**metadata,'payloadDigest':digest(bundle)}))
    with pytest.raises(ValueError,match='differs'):initial.validate_bundle(profile,tmp_path/'release.bundle',tmp_path/'bundle-metadata.json')
