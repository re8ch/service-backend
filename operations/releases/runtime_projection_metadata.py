"""Fixed native Secret operations whose responses never contain Secret values.

Only the two reviewed PostgreSQL projections are reachable. Empty projections
are created with POST, never an upsert that could prune existing owned keys.
kubectl consumes
the node-owned credential; this module never opens or exports that credential.
"""
from __future__ import annotations

import contextlib
import http.client
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import tempfile
import threading
import time
import urllib.parse

KUBECONFIG = '/etc/rancher/k3s/k3s.yaml'
NAMESPACE = 'tenant-infrastructure'
NAMES = frozenset({'catalog-read-adapter-database', 'runtime-source-broker-database'})
MANAGER = 're8ch-release/observability-chart-birfucate-metering-tenant-infrastructure'
ACCEPT = 'application/json;as=PartialObjectMetadata;g=meta.k8s.io;v=v1'
MAX_BODY = 128 * 1024


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__('localhost', timeout=20)
        self.socket_path = str(path)

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.socket_path)


@contextlib.contextmanager
def proxy(path, method):
    with tempfile.TemporaryDirectory(prefix='re8ch-runtime-metadata-') as directory:
        os.chmod(directory, 0o700)
        endpoint = Path(directory) / 'proxy.sock'
        rejected = '|'.join(sorted({'GET', 'POST', 'PUT', 'PATCH', 'DELETE', 'CONNECT', 'OPTIONS', 'HEAD', 'TRACE'} - {method}))
        process = subprocess.Popen([
            'kubectl', '--kubeconfig', KUBECONFIG, 'proxy', '--unix-socket', str(endpoint),
            '--accept-hosts=^localhost$', '--accept-paths=^' + re.escape(path) + '$',
            '--reject-paths=^$', '--reject-methods=^(' + rejected + ')$'],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        def stop():
            try:
                process.kill()
            except ProcessLookupError:
                pass
        timer = threading.Timer(25, stop)
        timer.daemon = True
        timer.start()
        try:
            deadline = time.monotonic() + 5
            while not endpoint.exists():
                if process.poll() is not None or time.monotonic() >= deadline:
                    raise ValueError('fixed Secret metadata transport unavailable')
                time.sleep(0.02)
            yield endpoint
        finally:
            timer.cancel()
            if process.poll() is None:
                process.terminate()
            try:
                process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=2)


def response_metadata(value, name, *, dry_run=False):
    if (not isinstance(value, dict) or set(value) != {'apiVersion', 'kind', 'metadata'}
            or value['apiVersion'] != 'meta.k8s.io/v1' or value['kind'] != 'PartialObjectMetadata'):
        raise ValueError('Secret response is not metadata-only; no fallback is allowed')
    meta = value['metadata']
    if (not isinstance(meta, dict) or meta.get('name') != name or meta.get('namespace') != NAMESPACE
            or (not dry_run and (not isinstance(meta.get('uid'), str) or not meta['uid']
                or not isinstance(meta.get('resourceVersion'), str) or not meta['resourceVersion']))
            or meta.get('deletionTimestamp')):
        raise ValueError('fixed Secret metadata identity differs')
    # Do not retain annotations (including historical last-applied bodies),
    # managedFields, or any unneeded metadata in plans, receipts or diagnostics.
    return {'name': name, 'namespace': NAMESPACE, 'uid': meta.get('uid'),
            'resourceVersion': meta.get('resourceVersion'), 'labels': meta.get('labels', {})}


def request(name, *, desired=None, dry_run=False):
    read_only = name == 'registry-promotion-binding' and desired is None
    if (name not in NAMES and not read_only) or type(dry_run) is not bool or (dry_run and desired is None):
        raise ValueError('unknown fixed Secret projection')
    path = '/api/v1/namespaces/' + NAMESPACE + '/secrets/' + name
    method, body, target = 'GET', None, path
    if desired is not None:
        if (set(desired) != {'apiVersion', 'kind', 'metadata', 'type'}
                or desired.get('apiVersion') != 'v1' or desired.get('kind') != 'Secret'
                or desired.get('type') != 'Opaque'
                or desired.get('metadata', {}).get('name') != name
                or desired['metadata'].get('namespace') != NAMESPACE
                or set(desired['metadata']) - {'name', 'namespace', 'labels', 'annotations'}):
            raise ValueError('only an empty fixed projection can be applied')
        method = 'POST'
        path = '/api/v1/namespaces/' + NAMESPACE + '/secrets'
        query = {'fieldManager': MANAGER}
        if dry_run:
            query['dryRun'] = 'All'
        target = path + '?' + urllib.parse.urlencode(query)
        body = json.dumps(desired).encode()
    headers = {'Accept': ACCEPT, 'Accept-Encoding': 'identity'}
    if body is not None:
        headers['Content-Type'] = 'application/json'
    connection = None
    try:
        with proxy(path, method) as endpoint:
            connection = UnixConnection(endpoint)
            connection.request(method, target, body=body, headers=headers)
            response = connection.getresponse()
            if method == 'GET' and response.status == 404:
                return None
            if response.status != (200 if method == 'GET' else 201):
                raise ValueError('fixed Secret metadata API rejected operation: ' + str(response.status))
            raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise ValueError('fixed Secret metadata response exceeds its bound')
            try:
                value = json.loads(raw)
            except (ValueError, UnicodeDecodeError):
                raise ValueError('invalid fixed Secret metadata response') from None
            return response_metadata(value, name, dry_run=dry_run)
    except (OSError, http.client.HTTPException):
        raise ValueError('fixed Secret metadata transport failed') from None
    finally:
        if connection:
            connection.close()
