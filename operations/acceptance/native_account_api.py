"""Temporary API client. Credentials stay in memory; receipts contain no tokens.

Run remotely under the approved operator identity. The admin binding is used
only for synthetic-account setup/deletion. Business calls use a real password
grant issued by GoTrue, never a minted or impersonated administrator JWT.
"""
import argparse
import base64
import json
import os
import re
import resource
from pathlib import Path
import secrets
import signal
import socket
import sys
import socketserver
import subprocess
import time
import urllib.error
import urllib.request
import urllib.parse

ROOT = Path('/var/tmp/biziops-native-api-acceptance')
IDENTITY = 'https://db-rw.re8ch.com/auth/v1'
GATEWAY = 'https://api.re8ch.com/auth'
MCP = 'https://tools.service.re8ch.com/tenant-native/mcp'


def kubectl(*args):
    return json.loads(subprocess.check_output(['sudo', '-n', 'kubectl', *args, '-o', 'json']))


def bound_secret(namespace, name, key):
    obj = kubectl('get', 'secret', name, '-n', namespace)
    return base64.b64decode(obj['data'][key]).decode()


def http(method, url, body=None, headers=None):
    h = {'Accept': 'application/json', **(headers or {})}
    raw = None if body is None else json.dumps(body).encode()
    if raw is not None:
        h['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=raw, headers=h, method=method)
    try:
        response = urllib.request.urlopen(req, timeout=50)
    except urllib.error.HTTPError as error:
        response = error
    raw = response.read()
    try:
        value = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        messages = [json.loads(line[6:]) for line in raw.decode().splitlines() if line.startswith('data: ') and line[6:].strip()]
        value = messages[-1] if messages else {'nonJsonResponse': True}
    return response.status, value, dict(response.headers)


def safe(value, protected=()):
    if isinstance(value, dict):
        return {k: '[redacted]' if any(x in k.lower() for x in ['token', 'password', 'secret', 'cookie', 'apikey']) else safe(v, protected) for k, v in value.items()}
    if isinstance(value, list):
        return [safe(v, protected) for v in value]
    if isinstance(value, str):
        if 'eyJ' in value or 'Bearer ' in value:
            return '[redacted credential-bearing text]'
        for secret in protected:
            if secret:
                value = value.replace(secret, '[redacted]')
    return value


class Client:
    def __init__(self):
        self.admin = bound_secret('auth', 're8ch-auth-gateway-secrets', 'IDENTITY_GOTRUE_SERVICE_ROLE_KEY')
        self.anon = bound_secret('supabase-identity', 'supabase-identity-secrets', 'ANON_KEY')
        self.password = secrets.token_urlsafe(32)
        self.email = 'native-api-acceptance-' + str(int(time.time())) + '@example.invalid'
        self.user = None
        self.token = None
        self.refresh = None
        self.session = None
        self.counter = 0
        self.admin_fixture = False

    def admin_call(self, method, path, body=None):
        return http(method, IDENTITY + '/admin/users' + path, body,
                    {'Authorization': 'Bearer ' + self.admin, 'apikey': self.admin})

    def start(self):
        status, body, _ = self.admin_call('POST', '', {'email': self.email, 'password': self.password, 'email_confirm': True, 'user_metadata': {'display_name': 'Disposable native API acceptance'}})
        assert status in {200, 201}, 'native account creation failed: HTTP ' + str(status)
        self.user = body['id']
        status, body, _ = http('POST', IDENTITY + '/token?grant_type=password', {'email': self.email, 'password': self.password}, {'apikey': self.anon})
        assert status == 200, 'native password grant failed: HTTP ' + str(status)
        self.token = body['access_token']
        self.refresh = body['refresh_token']
        status, body, _ = http('POST', IDENTITY + '/token?grant_type=refresh_token', {'refresh_token': self.refresh}, {'apikey': self.anon})
        assert status == 200, 'native refresh grant failed: HTTP ' + str(status)
        self.token, self.refresh = body['access_token'], body['refresh_token']
        rejected, _, _ = http('POST', IDENTITY + '/token?grant_type=password', {'email': self.email, 'password': secrets.token_urlsafe(32)}, {'apikey': self.anon})
        assert rejected in {400, 401}, 'invalid password unexpectedly accepted'
        claims = json.loads(base64.urlsafe_b64decode(self.token.split('.')[1] + '==='))
        assert claims['sub'] == self.user and claims['role'] == 'authenticated'
        status, body, _ = self.user_call('GET', IDENTITY + '/user')
        assert status == 200 and body['id'] == self.user
        return {'phase': 'ordinary-user-authenticated', 'userId': self.user, 'role': claims['role'], 'nativePasswordGrant': 200, 'nativeUserinfo': 200, 'nativeRefreshGrant': 200, 'invalidPasswordRejected': True, 'credentialsReturned': False}

    def user_call(self, method, url, body=None, headers=None):
        return http(method, url, body, {'Authorization': 'Bearer ' + self.token, **({'apikey': self.anon} if url.startswith(IDENTITY) else {}), **(headers or {})})

    def rpc(self, method, params, tenant=''):
        self.counter += 1
        headers = {'Accept': 'application/json, text/event-stream'}
        if tenant:
            headers['X-RE8CH-Tenant'] = tenant
        if self.session:
            headers['Mcp-Session-Id'] = self.session
        status, value, response_headers = self.user_call('POST', MCP, {'jsonrpc': '2.0', 'id': self.counter, 'method': method, 'params': params}, headers)
        self.session = response_headers.get('Mcp-Session-Id', response_headers.get('Mcp-Session-ID', self.session))
        return {'http': status, 'body': value}

    def command(self, command):
        if command['action'] == 'tool':
            return self.rpc('tools/call', {'name': command['name'], 'arguments': command.get('arguments', {})}, command.get('tenant', ''))
        if command['action'] == 'initialize':
            return self.rpc('initialize', {'protocolVersion': '2025-03-26', 'capabilities': {}, 'clientInfo': {'name': 'biziops-native-api-acceptance', 'version': '1'}}, command.get('tenant', ''))
        if command['action'] == 'list':
            return self.rpc('tools/list', {}, command.get('tenant', ''))
        if command['action'] == 'select_native_organization':
            ref = command['tenant']
            status, body, _ = self.user_call('POST', 'https://db-rw.re8ch.com/identity/rest/v1/rpc/select_active_organization', {'p_tenant_ref': ref}, {'apikey': self.anon, 'Accept-Profile': 'api', 'Content-Profile': 'api'})
            return {'http': status, 'body': body}
        if command['action'] in {'archive_fixture', 'fixture_dependencies'}:
            ref = command['tenant']
            assert ref.startswith('api-accept-') and ref.replace('-', '').isalnum()
            if command['action'] == 'archive_fixture':
                url, method = GATEWAY + '/v2/organizations/' + ref, 'DELETE'
            else:
                svc = kubectl('get', 'service', 'tenant-control-controller', '-n', 'tenant-infrastructure')
                url, method = 'http://' + svc['spec']['clusterIP'] + '/v1/organization-dependencies/' + ref, 'GET'
            status, body, _ = self.user_call(method, url)
            return {'http': status, 'body': body}
        if command['action'] == 'get':
            assert command['path'].startswith('/v2/')
            status, body, _ = self.user_call('GET', GATEWAY + command['path'])
            return {'http': status, 'body': body}
        raise ValueError('unsupported client command')

    def cleanup(self):
        result = {}
        try:
            if self.admin_fixture and self.token:
                status, _, _ = self.user_call('DELETE', GATEWAY + '/v2/organizations/admin/members/' + self.user)
                result['adminMembershipRevoked'] = status == 200
            if self.token:
                status, _, _ = self.user_call('POST', IDENTITY + '/logout?scope=global')
                result['logoutHttp'] = status
                if self.refresh:
                    status, _, _ = http('POST', IDENTITY + '/token?grant_type=refresh_token', {'refresh_token': self.refresh}, {'apikey': self.anon})
                    result['revokedRefreshRejected'] = status in {400, 401}
        finally:
            if self.user:
                status, _, _ = self.admin_call('DELETE', '/' + self.user, {'should_soft_delete': True})
                result.update(accountDeleted=status in {200, 204}, deleteHttp=status)
                if self.token:
                    status, _, _ = self.user_call('GET', IDENTITY + '/user')
                    result['deletedAccountRejected'] = status in {401, 403, 404}
            else:
                result['accountCreated'] = False
        return result


def serve(admin_fixture=False):
    os.umask(0o077)
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    ROOT.mkdir(mode=0o700, exist_ok=True)
    path = ROOT / 'client.sock'
    if path.exists():
        raise RuntimeError('an acceptance client already owns this socket')
    def terminate(signum, frame):
        signal.signal(signum, signal.SIG_IGN)
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, terminate)
    client = Client()
    client.admin_fixture = admin_fixture
    socket_owned = False
    try:
        receipt = client.start()
        (ROOT / 'ready.json').write_text(json.dumps(receipt))

        class Handler(socketserver.StreamRequestHandler):
            def handle(self):
                try:
                    command = json.loads(self.rfile.readline(1024 * 1024))
                    if command['action'] == 'stop':
                        server.stopping = True
                        result = {'stopping': True}
                    else:
                        result = client.command(command)
                    protected = [client.admin, client.anon, client.password, client.token, client.refresh]
                    if command.get('name') == 'tenant_secret_upsert':
                        protected += list(command.get('arguments', {}).get('values', {}).values())
                    encoded = json.dumps(result)
                    if any(v and v in encoded for v in protected):
                        result['credentialEchoDetected'] = True
                    self.wfile.write((json.dumps(safe(result, protected)) + '\n').encode())
                except Exception as error:
                    self.wfile.write((json.dumps({'error': type(error).__name__}) + '\n').encode())

        path = ROOT / 'client.sock'
        with socketserver.UnixStreamServer(str(path), Handler) as server:
            socket_owned = True
            server.timeout = 1
            server.stopping = False
            deadline = time.monotonic() + (600 if admin_fixture else 2400)
            while not server.stopping and time.monotonic() < deadline:
                server.handle_request()
    finally:
        result = client.cleanup()
        (ROOT / 'cleanup.json').write_text(json.dumps(result))
        if socket_owned:
            (ROOT / 'client.sock').unlink(missing_ok=True)


def send_commands(commands=None):
    if commands is None:
        commands = json.load(sys.stdin)
    if not isinstance(commands, list):
        commands = [commands]
    for case in commands:
        command = case.get('request', case)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(100)
            connection.connect(str(ROOT / 'client.sock'))
            connection.sendall((json.dumps(command) + '\n').encode())
            result = json.loads(connection.makefile('rb').readline(1024 * 1024))
        print(json.dumps(safe(result)))
        if result.get('credentialEchoDetected'):
            raise SystemExit('native business API echoed credential material; response redacted')
        body = result.get('body', {})
        payload = body.get('result', {}).get('structuredContent', {})
        operation = payload.get('result', payload) if isinstance(payload, dict) else {}
        failed = result.get('http', 200) >= 400 or result.get('error') or body.get('error') or body.get('result', {}).get('isError') or (isinstance(operation, dict) and operation.get('exit_code', 0) != 0)
        if bool(failed) != (case.get('expect') == 'denied'):
            raise SystemExit('API result differs from the declared case expectation')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--send', action='store_true', help='send JSON cases from stdin to the in-memory client')
    parser.add_argument('--phase', choices=['namespace', 'resources', 'consumer', 'exposure', 'denials', 'teardown'])
    parser.add_argument('--tenant', help='fresh disposable organization reference, starting api-accept-')
    parser.add_argument('--node', help='explicit single-worker placement for bounded fixture capacity')
    parser.add_argument('--cases', type=Path, default=Path(__file__).with_name('native_account_cases.json'))
    parser.add_argument('--root', type=Path, default=ROOT, help='private operator-owned socket/receipt directory')
    parser.add_argument('--admin-fixture', action='store_true', help='revoke this fresh fixture account own Admin membership during cleanup')
    args = parser.parse_args()
    ROOT = args.root
    if args.send:
        if args.phase:
            if not args.tenant or not re.fullmatch(r'api-accept-[a-z0-9-]{1,60}', args.tenant) or not args.node or not re.fullmatch(r'[a-z0-9][a-z0-9.-]{0,62}', args.node):
                parser.error('phase execution requires a disposable --tenant and explicit --node')
            text = args.cases.read_text().replace('${TENANT}', args.tenant).replace('${NODE}', args.node)
            send_commands(json.loads(text)[args.phase])
        else:
            send_commands()
    else:
        serve(admin_fixture=args.admin_fixture)
