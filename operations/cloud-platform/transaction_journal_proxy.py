"""Bounded same-service proxy to the single durable transaction journal role."""
import json
import os
import re
import urllib.error
import urllib.request

JOURNAL_ORIGIN = 'http://re8ch-release-journal.ai-operations.svc.cluster.local:19443'
MAX_BODY = 1024 * 1024


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def request(method, path, headers, body=None):
    origin = os.getenv('GITOPS_TRANSACTION_ORIGIN', '')
    if origin != JOURNAL_ORIGIN or os.getenv('GITOPS_TRANSACTION_ROLE') == 'journal':
        return 503, {'error': 'transaction_journal_routing_invalid'}
    if method not in {'GET', 'POST'} or not re.fullmatch(r'/v1/gitops/transactions(?:/txn_[0-9a-f]{64}(?:/(?:resume|checkpoints))?)?', path):
        return 404, {'error': 'not_found'}
    encoded = None if body is None else json.dumps(body).encode()
    if encoded is not None and len(encoded) > 16384:
        return 413, {'error': 'transaction_request_too_large'}
    outgoing = {'Content-Type': 'application/json'}
    # Forward the original bearer only: the journal authenticates it independently.
    if authorization := headers.get('Authorization'):
        outgoing['Authorization'] = authorization
    req = urllib.request.Request(origin + path, method=method, data=encoded, headers=outgoing)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    try:
        try:
            response = opener.open(req, timeout=15)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            if response.status not in {200, 202, 400, 401, 403, 404, 409, 413, 503}:
                return 503, {'error': 'transaction_journal_unavailable'}
            raw = response.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                return 503, {'error': 'transaction_journal_response_too_large'}
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                return 503, {'error': 'transaction_journal_response_invalid'}
            return response.status, payload
    except (OSError, ValueError):
        return 503, {'error': 'transaction_journal_unavailable'}
