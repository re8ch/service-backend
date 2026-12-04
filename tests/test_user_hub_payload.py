import base64
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import zipfile

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
import prepare_user_hub as payload
import user_hub_image as image


@pytest.fixture
def source(tmp_path):
    root=tmp_path/'product';(root/'public').mkdir(parents=True);(root/'scripts').mkdir()
    for name,data in {'index.html':b'index references app.js?v=old','app.js':b'APPLICATION',
                      'qrcode.js':b'QR-LIBRARY','platform-users.js':b'PLATFORM'}.items():
        (root/'public'/name).write_bytes(data)
    (root/'Dockerfile').write_text('FROM reviewed-base\nCOPY public/ /usr/share/nginx/html/\n')
    (root/'nginx-main.conf').write_text('http { include /etc/nginx/conf.d/*.conf; }')
    (root/'nginx.conf').write_text('server {root /usr/share/nginx/html; location / {try_files $uri =404;}}')
    # A deliberately tiny publisher proves the adapter invokes the locked
    # provider transform after QR assembly; this is not a second implementation.
    (root/'scripts/publish_cos.py').write_text('def versioned_index(contents):\n    return b"VERSIONED:"+contents["index.html"]+b":"+contents["app.js"]\n')
    subprocess.run(['git','init','-q',str(root)],check=True)
    subprocess.run(['git','-C',str(root),'add','.'],check=True)
    subprocess.run(['git','-C',str(root),'-c','user.name=Fixture','-c','user.email=fixture@example.invalid',
                    '-c','commit.gpgsign=false','commit','-qm','fixture'],check=True)
    revision=subprocess.check_output(['git','-C',str(root),'rev-parse','HEAD'],text=True).strip()
    files=payload.public_files(root)
    lock={'schemaVersion':'delivery.re8ch.com/user-hub-payload/v1','repository':'re8ch/user-hub','revision':revision,
          'validation':{'artifactDigest':'pending','run':1},
          'publicTreeDigest':payload.sha(payload.canonical([[name,payload.sha(data)] for name,data in files.items()])),
          'configurationDigests':{name:payload.sha((root/name).read_bytes()) for name in
              ['Dockerfile','nginx.conf','nginx-main.conf','scripts/publish_cos.py']}}
    archive=tmp_path/'validated.zip'
    with zipfile.ZipFile(archive,'w') as bundle:
        bundle.writestr('revision',revision+'\n')
        for name,data in files.items():bundle.writestr('public/'+name,data)
    lock['validation']['artifactDigest']=payload.sha(archive.read_bytes())
    lock_path=tmp_path/'lock.json';lock_path.write_text(json.dumps(lock))
    return root,lock_path,archive


def test_prepared_context_is_same_validated_payload_and_isolated_from_legacy_overlay(source,tmp_path):
    root,lock,archive=source
    assert payload.verify_artifact(archive,lock)==json.loads(lock.read_text())['publicTreeDigest']
    output=tmp_path/'context';evidence=payload.prepare(root,output,lock_path=lock)
    app=b'QR-LIBRARY\nAPPLICATION'
    assert (output/'public/app.js').read_bytes()==app
    assert (output/'public/index.html').read_bytes()==b'VERSIONED:index references app.js?v=old:'+app
    assert (output/'public/platform-users.js').read_bytes()==b'PLATFORM'
    for name in ['Dockerfile','nginx.conf']:
        data=(output/name).read_text()
        assert payload.WEBROOT in data and '/usr/share/nginx/html' not in data
    assert evidence['buildConfigDigest']!=evidence['preparedTreeDigest']
    assert (root/'public/app.js').read_bytes()==b'APPLICATION'
    assert not (output/'public/payload-evidence.json').exists()


@pytest.mark.parametrize('change',['asset','config','publisher','symlink','revision'])
def test_changed_source_or_build_configuration_cannot_reuse_validated_lock(source,tmp_path,change):
    root,lock,_=source
    if change=='asset':(root/'public/app.js').write_text('unreviewed')
    elif change=='config':(root/'nginx.conf').write_text('proxy_pass evil;')
    elif change=='publisher':(root/'scripts/publish_cos.py').write_text('raise SystemExit("unexpected code")')
    elif change=='symlink':(root/'public/leak').symlink_to(lock)
    else:
        value=json.loads(lock.read_text());value['revision']='a'*40;lock.write_text(json.dumps(value))
    with pytest.raises(ValueError):payload.prepare(root,tmp_path/'context',lock_path=lock)


def test_wrong_artifact_and_nonempty_context_fail_closed(source,tmp_path):
    root,lock,archive=source
    archive.write_bytes(archive.read_bytes()+b'changed')
    with pytest.raises(ValueError,match='artifact digest'):payload.verify_artifact(archive,lock)
    context=tmp_path/'context';context.mkdir();(context/'old').write_text('old')
    with pytest.raises(ValueError,match='empty'):payload.prepare(root,context,lock_path=lock)


def test_packaging_configuration_is_part_of_locked_image_subject(source,tmp_path):
    root,lock,_=source
    evidence=payload.prepare(root,tmp_path/'first',lock_path=lock)
    value=json.loads(lock.read_text());value['packaging']={key:evidence[key] for key in
        ['preparedTreeDigest','preparedConfigurationDigests','webroot','buildConfigDigest']}
    value['packaging']['webroot']='/unexpected';lock.write_text(json.dumps(value))
    with pytest.raises(ValueError,match='configuration differs'):
        payload.prepare(root,tmp_path/'second',lock_path=lock)


def test_image_verification_pins_workflow_subject_and_complete_payload_configuration(monkeypatch):
    reference=image.REPOSITORY+'@sha256:'+'a'*64
    expected=image.predicate()
    statement={'_type':'https://in-toto.io/Statement/v0.1','predicateType':image.TYPE,
               'subject':[{'name':image.REPOSITORY,'digest':{'sha256':'a'*64}}],'predicate':expected}
    calls=[]
    def run(argv,**kwargs):
        calls.append(argv)
        return type('Result',(),{'stdout':json.dumps({'payload':base64.b64encode(json.dumps(statement).encode()).decode()})})()
    assert image.verify(reference,run=run)==expected
    assert image.SIGNER in calls[0] and image.ISSUER in calls[0] and calls[0][-1]==reference
    statement['predicate']={**expected,'buildConfigDigest':'sha256:'+'b'*64}
    with pytest.raises(ValueError,match='payload/configuration'):image.verify(reference,run=run)
    statement['predicate']=expected;statement['subject'][0]['digest']['sha256']='b'*64
    with pytest.raises(ValueError):image.verify(reference,run=run)
    for invalid in ['registry.re8ch.com/auth/user-hub:latest',image.REPOSITORY+'@sha256:abc','$(touch injected)']:
        with pytest.raises(ValueError):image.verify(invalid,run=run)
