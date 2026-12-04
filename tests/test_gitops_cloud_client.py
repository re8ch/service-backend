import json
import os
import subprocess
import pytest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "operations/gitops-intent/gitops"


def invoke(*args, env=None):
    return subprocess.run([str(CLI), *args], text=True, capture_output=True,
                          env={**os.environ, **(env or {})})


def test_apply_requires_remote_identity_without_checkout():
    result = invoke("apply", "--plan", "pln_" + "a" * 24, "--digest", "sha256:" + "b" * 64,
                    "--idempotency-key", "request-1234", env={"GITOPS_CLOUD_URL": "", "GITOPS_TOKEN": ""})
    assert result.returncode == 2
    failure = json.loads(result.stderr)
    assert "short-lived" in failure["error"]
    assert failure["guidance"]


def test_rollback_requires_remote_identity_and_explicit_history_receipt():
    result = invoke("rollback", "op_" + "a" * 24, "--receipt", "sha256:" + "b" * 64,
                    "--approval", "issue://3622/approved", "--idempotency-key", "rollback-1234",
                    env={"GITOPS_CLOUD_URL": "", "GITOPS_TOKEN": ""})
    assert result.returncode == 2
    assert "short-lived" in json.loads(result.stderr)["error"]


def test_transaction_status_and_resume_use_exact_api_contract():
    import http.server
    import threading
    requests = []
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(('GET', self.path, None, self.headers.get('Authorization')))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"state":"AwaitingPrerequisite","canResume":false}')
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            requests.append(('POST', self.path, body, self.headers.get('Authorization')))
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"state":"Executing","canResume":false}')
        def log_message(self, *args):
            pass
    server = http.server.HTTPServer(('127.0.0.1', 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    env = {'GITOPS_CLOUD_URL': 'http://127.0.0.1:' + str(server.server_port), 'GITOPS_TOKEN': 'test-only-token'}
    tid = 'txn_' + 'a' * 64
    digest = 'sha256:' + 'a' * 64
    try:
        status = invoke('transaction', 'status', tid, env=env)
        assert status.returncode == 0 and json.loads(status.stdout)['state'] == 'AwaitingPrerequisite'
        result = invoke('transaction', 'resume', tid, '--digest', digest,
                        '--idempotency-key', 'request-0000000001', env=env)
        assert result.returncode == 0 and json.loads(result.stdout)['state'] == 'Executing'
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
    assert requests == [('GET', '/v1/gitops/transactions/' + tid, None, 'Bearer test-only-token'),
                        ('POST', '/v1/gitops/transactions/' + tid + '/resume',
                         {'transactionDigest': digest, 'idempotencyKey': 'request-0000000001'}, 'Bearer test-only-token')]
    assert 'test-only-token' not in status.stdout + result.stdout


@pytest.mark.parametrize("machine_error", ["transaction_not_resumable", "SECRET_UPSTREAM_ERROR"])
def test_conflict_preserves_controlled_code_and_status_guidance_without_upstream_secrets(machine_error):
    import http.server
    import threading
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.send_response(409);self.end_headers()
            self.wfile.write(json.dumps({'error':machine_error,
                'reason':'SECRET_UPSTREAM_TOKEN','detail':self.headers.get('Authorization')}).encode())
        def log_message(self,*a): pass
    server=http.server.HTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:
        response=invoke('transaction','resume','txn_'+'a'*64,'--digest','sha256:'+'a'*64,
                        '--idempotency-key','stable-request',env={'GITOPS_CLOUD_URL':'http://127.0.0.1:'+str(server.server_port),
                                                               'GITOPS_TOKEN':'SECRET_BEARER'})
    finally:
        server.shutdown();thread.join();server.server_close()
    failure=json.loads(response.stderr)
    assert response.returncode==2 and failure['httpStatus']==409
    if machine_error == 'transaction_not_resumable':
        assert failure['code']==machine_error
    else:
        assert 'code' not in failure
    assert 'transaction status' in failure['guidance'] and 'unknown' in failure['guidance']
    assert 'SECRET' not in response.stdout+response.stderr
