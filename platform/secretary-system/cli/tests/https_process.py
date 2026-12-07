"""Test the native binary over TLS against the actual FastAPI routes and fake ledger."""
import json
import os
from pathlib import Path
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

BINARY = str(Path(sys.argv.pop(1)).resolve())
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'app'))
from fastapi.testclient import TestClient
from secretary import api

TOKEN = 'synthetic-secretary-token'


class Ledger:
    def stream(self, **kwargs):
        return [{'seq': 12, 'event': {'type': 'delivery.provider_accepted'}}] if kwargs['after_seq'] < 12 else []

    def interaction(self, key):
        return [{'seq': 3, 'adopted': True, 'observation': {'interaction_id': key}}]

    def topology(self):
        return {'declared': [], 'observed': []}

    def discrepancies(self):
        return []


class NativeReads(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name)
        def openssl(*args):
            subprocess.run(['openssl', *args], check=True, capture_output=True)
        openssl('req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                '-subj', '/CN=Secretary Test CA', '-keyout', str(cls.root / 'ca-key.pem'), '-out', str(cls.root / 'ca.pem'))
        openssl('req', '-new', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN=localhost',
                '-keyout', str(cls.root / 'key.pem'), '-out', str(cls.root / 'leaf.csr'))
        ext = cls.root / 'extensions.cnf'
        ext.write_text('subjectAltName=DNS:localhost\nbasicConstraints=critical,CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n')
        openssl('x509', '-req', '-in', str(cls.root / 'leaf.csr'), '-CA', str(cls.root / 'ca.pem'),
                '-CAkey', str(cls.root / 'ca-key.pem'), '-CAcreateserial', '-days', '1',
                '-extfile', str(ext), '-out', str(cls.root / 'leaf.pem'))
        cls.env = patch.dict(os.environ, {'SECRETARY_QUERY_TOKEN': TOKEN})
        cls.env.start()
        cls.db = patch.object(api, 'db', return_value=Ledger())
        cls.db.start()
        cls.client = TestClient(api.app)
        owner = cls

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                owner.requests.append(self.path)
                if owner.mode == 'redirect':
                    status, body = 302, b''
                elif owner.mode == 'oversize':
                    status, body = 200, b'x' * (4 * 1024 * 1024 + 1)
                elif owner.mode == 'invalid_shape':
                    status, body = 200, b'{}'
                elif owner.mode == 'invalid_json':
                    status, body = 200, TOKEN.encode()
                else:
                    # Preserve an externally mounted base path without exposing any write adapter.
                    result = owner.client.get(self.path.removeprefix('/secretary'), headers={
                        'X-Secretary-Query-Token': self.headers.get('X-Secretary-Query-Token', '')})
                    status, body = result.status_code, result.content
                self.send_response(status)
                if status == 302:
                    self.send_header('Location', owner.base + 'redirect-target')
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                    pass

        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(str(cls.root / 'leaf.pem'), str(cls.root / 'key.pem'))
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.base = f'https://localhost:{cls.server.server_port}/secretary/'
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        cls.client.close()
        cls.db.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    def setUp(self):
        type(self).mode = 'normal'
        type(self).requests = []

    def invoke(self, *args, token=TOKEN, trusted=True, url=None):
        env = {k: v for k, v in os.environ.items() if k.lower() not in
               {'http_proxy', 'https_proxy', 'all_proxy', 'secretary_query_token', 'secretary_ca_file'}}
        env['SECRETARY_URL'] = url or self.base
        if token is not None:
            env['SECRETARY_QUERY_TOKEN'] = token
        if trusted:
            env['SECRETARY_CA_FILE'] = str(self.root / 'ca.pem')
        return subprocess.run([BINARY, *args], env=env, capture_output=True, text=True, timeout=30)

    def failure(self, result, code):
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '')
        self.assertEqual(json.loads(result.stderr), {'status': 'failed', 'code': code})
        self.assertNotIn(TOKEN, result.stderr)

    def test_native_reads_use_real_api_contract(self):
        cases = [(['topology'], {'declared': [], 'observed': []}),
                 (['discrepancies'], {'items': []}),
                 (['interaction', '--id', 'demo'], {'interaction_id': 'demo', 'observations':
                    [{'seq': 3, 'adopted': True, 'observation': {'interaction_id': 'demo'}}]})]
        for args, expected in cases:
            p = self.invoke(*args)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(json.loads(p.stdout), expected)
        self.assertEqual(self.requests, ['/secretary/v1/topology', '/secretary/v1/discrepancies', '/secretary/v1/interactions/demo'])

    def test_paging_and_empty_cursor(self):
        p = self.invoke('events', '--after-seq', '9', '--limit', '5', '--incident-id', 'demo')
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)['next_after_seq'], 12)
        p = self.invoke('events', '--after-seq', '12')
        self.assertEqual(json.loads(p.stdout), {'items': [], 'next_after_seq': 12})
        self.assertEqual(self.requests[0], '/secretary/v1/event-stream?after_seq=9&limit=5&incident_id=demo')

    def test_auth_failure_is_nonzero(self):
        self.failure(self.invoke('events', token='wrong'), 'access_denied')

    def test_transport_bounds(self):
        for mode, code in [('redirect', 'redirect_refused'), ('oversize', 'response_too_large'),
                           ('invalid_json', 'invalid_upstream_json'), ('invalid_shape', 'invalid_upstream_shape')]:
            type(self).mode = mode
            before = len(self.requests)
            self.failure(self.invoke('events'), code)
            self.assertEqual(len(self.requests), before + 1)
        type(self).mode = 'normal'
        before = len(self.requests)
        self.failure(self.invoke('events', trusted=False), 'transport_failed')
        self.assertEqual(len(self.requests), before)

    def test_bad_inputs_never_contact_server(self):
        for args, code in [(['events', '--limit', '0'], 'invalid_limit'),
                           (['events', '--after-seq', '-1'], 'invalid_cursor'),
                           (['events', '--after-seq', '9223372036854775808'], 'invalid_cursor'),
                           (['events', '--limit', '1', '--limit', '2'], 'duplicate_argument'),
                           (['interaction', '--id', '../events'], 'invalid_id'),
                           (['notify'], 'invalid_arguments')]:
            self.failure(self.invoke(*args), code)
        self.failure(self.invoke('events', token=None), 'missing_token')
        self.failure(self.invoke('events', url='http://localhost/'), 'invalid_url')
        self.assertEqual(self.requests, [])

    def test_schema_is_exported_api_not_a_second_handwritten_contract(self):
        p = self.invoke('schema', token=None)
        self.assertEqual(p.returncode, 0)
        from secretary.read_contract import read_openapi
        self.assertEqual(json.loads(p.stdout), read_openapi(api.app))
        self.assertEqual(self.requests, [])


if __name__ == '__main__':
    unittest.main()
