"""Start the actual server entrypoint with journal-only mounts and no inventory."""
import base64
import json
import os
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid

import pytest

ROOT=Path(__file__).resolve().parents[1]


def probe(origin):
    statuses={}
    for path in ['/healthz','/readyz','/mcp','/k8s/configmaps','/cluster-bindings/re8ch',
                 '/v1/gitops/transaction-observations','/v1/gitops/transaction-consumers',
                 '/v1/gitops/transactions/txn_'+'a'*64]:
        request=urllib.request.Request(origin+path)
        try:
            with urllib.request.urlopen(request,timeout=1) as response:statuses[path]=response.status
        except urllib.error.HTTPError as error:statuses[path]=error.code
    assert statuses['/healthz']==statuses['/readyz']==200
    assert statuses['/mcp']==statuses['/k8s/configmaps']==statuses['/cluster-bindings/re8ch']==404
    assert statuses['/v1/gitops/transaction-observations']==statuses['/v1/gitops/transaction-consumers']==404
    assert statuses['/v1/gitops/transactions/txn_'+'a'*64]==401
    # A native-looking ID/generic credential cannot pass the identity boundary.
    payload=base64.urlsafe_b64encode(json.dumps({'iss':'https://db-rw.re8ch.com/auth/v1',
            'aud':'authenticated','token_use':'id'}).encode()).decode().rstrip('=')
    request=urllib.request.Request(origin+'/v1/gitops/transactions/txn_'+'a'*64,
                                   headers={'Authorization':'Bearer header.'+payload+'.invalid'})
    with pytest.raises(urllib.error.HTTPError) as denied:urllib.request.urlopen(request,timeout=1)
    assert denied.value.code==401
    return statuses


def wait_ready(origin,exit_status):
    for _ in range(150):
        if exit_status() is not None:pytest.fail('journal server entrypoint exited before readiness')
        try:
            with urllib.request.urlopen(origin+'/readyz',timeout=.3) as response:
                if response.status==200:return
        except (OSError,urllib.error.URLError):time.sleep(.1)
    pytest.fail('journal server entrypoint did not become ready')


def test_source_entrypoint_journal_needs_only_durable_store(tmp_path):
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    database=tmp_path/'transactions.sqlite'
    env={**os.environ,'GITOPS_TRANSACTION_ROLE':'journal','GITOPS_TRANSACTION_DATABASE':str(database),
         'WORKSPACE_ROOT':str(ROOT),'CONFIG_ROOT':str(tmp_path/'absent-config'),
         'NODE_INVENTORY_PATH':str(tmp_path/'absent-nodes'),'KUBECONFIG':str(tmp_path/'absent-kube'),
         'SSH_CONFIG':str(tmp_path/'absent-ssh'),'LISTEN_HOST':'127.0.0.1','LISTEN_PORT':str(port),
         'SENTRY_DSN':''}
    child=subprocess.Popen([sys.executable,str(ROOT/'operations/cloud-platform/server.py')],env=env,
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    try:
        origin='http://127.0.0.1:'+str(port);wait_ready(origin,child.poll);probe(origin)
        assert database.is_file()
        with sqlite3.connect(database) as connection:
            tables={row[0] for row in connection.execute("select name from sqlite_master where type='table'")}
        assert {'release_transactions','release_reservations'}.issubset(tables)
        assert not (tmp_path/'absent-nodes').exists() and not (tmp_path/'absent-kube').exists()
    finally:
        child.terminate();child.wait(timeout=5)


def test_published_image_entrypoint_with_reviewed_source_overlay(tmp_path):
    image=os.getenv('GITOPS_JOURNAL_IMAGE_SMOKE')
    if not image:pytest.skip('set exact already-published image for entrypoint compatibility smoke')
    tmp_path.chmod(0o777)
    name='journal-entrypoint-'+uuid.uuid4().hex[:12]
    args=['docker','run','-d','--rm','--platform','linux/amd64','--name',name,'--read-only',
          '--cap-drop','ALL','--security-opt','no-new-privileges','--tmpfs','/tmp:rw,size=16777216',
          '-p','127.0.0.1::19443','-v',str(tmp_path)+':/journal',
          '-v',str(ROOT/'operations/cloud-platform/server.py')+':/app/server.py:ro',
          '-v',str(ROOT/'operations/cloud-platform/native_gitops_auth.py')+':/app/native_gitops_auth.py:ro',
          '-e','GITOPS_TRANSACTION_ROLE=journal','-e','GITOPS_TRANSACTION_DATABASE=/journal/transactions.sqlite',
          '-e','WORKSPACE_ROOT=/srv/service-backend','-e','NODE_INVENTORY_PATH=/absent/nodes',
          '-e','KUBECONFIG=/absent/kube','-e','SSH_CONFIG=/absent/ssh','-e','SENTRY_DSN=',image]
    subprocess.run(args,check=True,capture_output=True)
    try:
        address=subprocess.check_output(['docker','port',name,'19443/tcp'],text=True).strip()
        def status():
            running=subprocess.check_output(['docker','inspect','--format','{{.State.Running}}',name],text=True).strip()
            return None if running=='true' else 1
        origin='http://'+address;wait_ready(origin,status);probe(origin)
        assert (tmp_path/'transactions.sqlite').is_file()
    finally:
        subprocess.run(['docker','rm','-f',name],check=True,capture_output=True)


@pytest.mark.parametrize('kind',['memory','relative','missing-parent','directory','corrupt'])
def test_journal_invalid_storage_never_advertises_ready(tmp_path,kind):
    database=tmp_path/'transactions.sqlite'
    if kind=='memory':database=':memory:'
    elif kind=='relative':database='relative.sqlite'
    elif kind=='missing-parent':database=tmp_path/'absent'/'transactions.sqlite'
    elif kind=='directory':database=tmp_path;tmp_path.mkdir(exist_ok=True)
    elif kind=='corrupt':database.write_bytes(b'not a sqlite database')
    env={**os.environ,'GITOPS_TRANSACTION_ROLE':'journal','GITOPS_TRANSACTION_DATABASE':str(database),
         'WORKSPACE_ROOT':str(ROOT),'LISTEN_HOST':'127.0.0.1','LISTEN_PORT':'0','SENTRY_DSN':''}
    child=subprocess.run([sys.executable,str(ROOT/'operations/cloud-platform/server.py')],env=env,
                          cwd=tmp_path,capture_output=True,timeout=5)
    assert child.returncode!=0
    assert not (tmp_path/'relative.sqlite').exists()
