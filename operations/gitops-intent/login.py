#!/usr/bin/env python3
"""Ephemeral PKCE login for the fixed GitOps intent client; never a token exporter."""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import webbrowser

from cloud_client import build_parser

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "cloud-platform"))
import native_gitops_auth as native_auth

ISSUER = native_auth.ISSUER
CLIENT = native_auth.CLIENT_ID
API = 'https://operate.tools.re8ch.com'
ADMIN_GROUP = 're8ch:k8s-admins'
TIMEOUT = 600


class LoginError(ValueError):
    pass


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise LoginError('Authentication redirect rejected')


def api_origin(value):
    parsed = urllib.parse.urlsplit(value)
    if (parsed.scheme != 'https' or parsed.hostname != 'operate.tools.re8ch.com'
            or parsed.port not in {None, 443} or parsed.username or parsed.password
            or parsed.path not in {'', '/'} or parsed.query or parsed.fragment):
        raise LoginError('GITOPS_CLOUD_URL must be the reviewed HTTPS operate.tools.re8ch.com origin')
    return API


def request_json(opener, url, *, data=None, token=None):
    headers = {'Accept': 'application/json', 'User-Agent': 'RE8CH-Cloud-Platform/1.0'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if data is not None:
        headers['Content-Type'] = 'application/x-www-form-urlencoded'
    try:
        request = urllib.request.Request(url, data=None if data is None else urllib.parse.urlencode(data).encode(), headers=headers)
        with opener.open(request, timeout=10) as response:
            raw = response.read(65537)
        if len(raw) > 65536:
            raise LoginError('Authentication response too large')
        value = json.loads(raw)
        if not isinstance(value, dict):
            raise LoginError('Invalid authentication response')
        return value
    except Exception:
        # Neither upstream bodies, URLs containing codes, nor tokens enter errors.
        raise LoginError('Authentication request failed') from None


def discovery(opener):
    value = request_json(opener, ISSUER + '/.well-known/openid-configuration')
    if value.get('issuer') != ISSUER:
        raise LoginError('Unexpected authentication issuer')
    for field in ('authorization_endpoint', 'token_endpoint', 'userinfo_endpoint'):
        parsed = urllib.parse.urlsplit(value.get(field, ''))
        if (parsed.scheme != 'https' or parsed.netloc != 'db-rw.re8ch.com' or not parsed.path.startswith('/auth/v1/')
                or parsed.username or parsed.password or parsed.query or parsed.fragment or not parsed.path.startswith('/')):
            raise LoginError('Authentication endpoints must use the existing issuer origin')
    if 'S256' not in value.get('code_challenge_methods_supported', []):
        raise LoginError('Issuer does not support required PKCE S256')
    return value


def validate_token(opener, endpoints, response, *, now=None):
    token = response.get('access_token')
    if (response.get('token_type', '').lower() != 'bearer' or not isinstance(token, str)
            or not token or len(token) > 32768 or any(c.isspace() for c in token)):
        raise LoginError('A bearer access token is required')
    try:
        native_auth.verify(token, opener=opener, now=now)
    except ValueError:
        raise LoginError('Access token is not a current native GitOps Admin identity') from None

    return token


def authorize(opener, endpoints, *, open_browser=webbrowser.open, timeout=TIMEOUT):
    verifier = secrets.token_urlsafe(48)
    state = secrets.token_urlsafe(32)
    callback_path = urllib.parse.urlsplit(native_auth.CALLBACK).path
    result = {}

    class Callback(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            parsed = urllib.parse.urlsplit(self.path)
            expected_host = '127.0.0.1:' + str(self.server.server_port)
            values = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
            valid = (self.headers.get('Host') == expected_host and parsed.path == callback_path
                     and secrets.compare_digest(values.get('state', [''])[0].encode(), state.encode())
                     and len(values.get('state', [])) == 1)
            if not valid:
                self.send_response(400)
                self.end_headers()
                self.wfile.write(b'Invalid login callback.')
                return
            if 'error' in values:
                result['error'] = True
            elif len(values.get('code', [])) == 1 and 0 < len(values['code'][0]) < 8192:
                result['code'] = values['code'][0]
            else:
                self.send_response(400)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            self.wfile.write(b'Login received. Return to the GitOps terminal; this window can be closed.')

    class Loopback(http.server.HTTPServer):
        def handle_error(self, request, client_address):
            pass  # Callback errors must never log request data or authorization codes.

        def get_request(self):
            connection, address = super().get_request()
            connection.settimeout(2)
            return connection, address

    with Loopback(('127.0.0.1', urllib.parse.urlsplit(native_auth.CALLBACK).port), Callback) as server:
        server.timeout = 0.5
        redirect = 'http://127.0.0.1:' + str(server.server_port) + callback_path
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip('=')
        url = endpoints['authorization_endpoint'] + '?' + urllib.parse.urlencode({
            'client_id': CLIENT, 'response_type': 'code', 'redirect_uri': redirect,
            'scope': 'openid', 'state': state,
            'code_challenge': challenge, 'code_challenge_method': 'S256',
        })
        print('Complete GitOps admin login in your browser. Waiting up to ' + str(timeout) + ' seconds.', file=sys.stderr)
        if not open_browser(url):
            raise LoginError('Could not open browser for GitOps login')
        deadline = time.monotonic() + timeout
        while not result and time.monotonic() < deadline:
            server.handle_request()
        if not result:
            raise LoginError('GitOps login timed out; callback listener closed')
        if result.get('error'):
            raise LoginError('GitOps login was denied')
        return request_json(opener, endpoints['token_endpoint'], data={
            'grant_type': 'authorization_code', 'client_id': CLIENT, 'code': result['code'],
            'redirect_uri': redirect, 'code_verifier': verifier,
        })


def open_existing_browser(url):
    """Open only a tab of an already running Chrome window on macOS."""
    if sys.platform != 'darwin':
        raise LoginError('Existing Chrome tab login currently requires macOS')
    script = '''on run argv
      tell application "System Events"
        if not (exists process "Google Chrome") then error "No existing Chrome process"
      end tell
      tell application "Google Chrome"
        if (count of windows) is 0 then error "No existing Chrome window"
        set w to front window
        make new tab at end of tabs of w with properties {URL:item 1 of argv}
        set active tab index of w to count of tabs of w
      end tell
    end run'''
    # The authorization URL contains no access token and is never logged.
    subprocess.run(['osascript', '-e', script, url], capture_output=True, check=True, timeout=10)
    return True


def run(argv, *, opener=None, open_browser=webbrowser.open, child=subprocess.run):
    if argv and argv[0] == '--existing-browser':
        argv = argv[1:]
        open_browser = open_existing_browser
    if not argv or argv[0] != '--' or len(argv) < 2:
        raise LoginError('usage: gitops login [--existing-browser] -- transaction status|resume ... (or apply|status|rollback)')
    args = argv[1:]
    build_parser().parse_args(args)  # Validate only existing intent commands before login.
    origin = api_origin(os.environ.get('GITOPS_CLOUD_URL', API))
    opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    endpoints = discovery(opener)
    response = authorize(opener, endpoints, open_browser=open_browser)
    token = validate_token(opener, endpoints, response)
    response.clear()  # In particular, never retain or persist a refresh token.
    print('GitOps administrator verified; running the fixed intent command.', file=sys.stderr)
    env = {**os.environ, 'GITOPS_CLOUD_URL': origin, 'GITOPS_TOKEN': token}
    try:
        return child([sys.executable, '-I', str(Path(__file__).resolve().with_name('cloud_client.py')), *args],
                     env=env, check=False).returncode
    finally:
        env.pop('GITOPS_TOKEN', None)
        token = None


def main():
    try:
        return run(sys.argv[1:])
    except KeyboardInterrupt:
        print('GitOps login cancelled; callback listener closed', file=sys.stderr)
        return 130
    except LoginError as error:
        print(str(error) + "; no token was exported to the shell.", file=sys.stderr)
        return 2
    except Exception:
        # Upstream, subprocess and OS exception text may include private inputs.
        print('GitOps login failed or timed out. No token was exported; check browser login and admin membership.', file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
