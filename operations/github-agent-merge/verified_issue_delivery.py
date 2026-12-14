"""One reviewed receiver recovery. Never copy the payload into a workflow input."""
import base64
import json
import os
import re
import sys
import time
import urllib.request

SOURCE = 'pillars-infra/network-gitops'
DEST = '8iops/agent-gitops'
WORKFLOW = '/repos/' + DEST + '/actions/workflows/agent-town-task.yml'
URL = 'https://github.com/' + SOURCE + '/issues/499'


def require(ok):
    if not ok:
        raise ValueError('delivery identity mismatch')


class Direct(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        raise ValueError('unexpected redirect')


def api(path, bearer, body=None, method=None):
    req = urllib.request.Request('https://api.github.com' + path,
        data=json.dumps(body).encode() if body is not None else None, method=method,
        headers={'Accept': 'application/vnd.github+json', 'Authorization': 'Bearer ' + bearer,
                 'Content-Type': 'application/json'})
    with urllib.request.build_opener(Direct()).open(req, timeout=15) as resp:
        return json.loads(resp.read(4194304) or b'{}')


def signed():
    def enc(raw):
        return base64.urlsafe_b64encode(raw).rstrip(b'=')
    now = int(time.time())
    message = b'.'.join(enc(json.dumps(d).encode()) for d in (
        {'alg': 'RS256', 'typ': 'JWT'},
        {'iss': os.environ['APP_ID'], 'iat': now-60, 'exp': now+300}))
    import cryptography.hazmat.primitives.serialization as serialization
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding
    private = serialization.load_pem_private_key(os.environ.pop('APP_PEM').encode(), password=None)
    return (message + b'.' + enc(private.sign(message, padding.PKCS1v15(), hashes.SHA256()))).decode()


def receipt():
    jwt = signed()
    require(api('/app', jwt)['slug'] == 're8ch-enterprise-collaboration')
    path = '/app/hook/deliveries'
    for page in range(1, 9):
        # The list endpoint uses cursor pagination. Only follow the API link.
        rows, link = delivery_page(path + '?per_page=100' if page == 1 else link, jwt)
        for row in rows:
            if row.get('repository_id') != 1435935851 or row['event'] != 'issues' or row['action'] != 'labeled':
                continue
            if not ('2026-12-14T01:36:30' <= row['delivered_at'] < '2026-12-14T01:37:30'):
                continue
            record = api(path + '/' + str(int(row['id'])), jwt)
            data = record['request']['payload']
            if data['issue']['id'] != 6836746671 or data['label']['name'] != 'agent:working':
                continue
            require(record['status_code'] == 202 and record['guid'] == row['guid']
                    and record['event'] == 'issues' and data['action'] == 'labeled'
                    and data['issue']['html_url'] == URL and data['repository']['full_name'] == SOURCE
                    and data['sender']['id'] == 368608246 and data['sender']['login'] == '8i-pulsar[bot]'
                    and data['installation']['id'] == row['installation_id'])
            guid = record['guid']
            require(re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', guid))
            with open(os.environ['GITHUB_OUTPUT'], 'a') as out:
                print('guid=' + guid, file=out)
            print('Verified Collaboration receipt', guid, 'HTTP 202')
            return
        if not link or not rows or rows[-1]['delivered_at'] < '2026-12-14T01:36:30':
            break
    raise ValueError('no matching Collaboration receipt')


def delivery_page(path, jwt):
    require(path.startswith('/app/hook/deliveries?'))
    request = urllib.request.Request('https://api.github.com' + path,
        headers={'Authorization': 'Bearer ' + jwt, 'Accept': 'application/vnd.github+json'})
    with urllib.request.build_opener(Direct()).open(request, timeout=15) as resp:
        match = re.search(r'<https://api\.github\.com(/app/hook/deliveries\?[^>]+)>; rel="next"', resp.headers.get('Link', ''))
        return json.load(resp), match.group(1) if match else None


def dispatch():
    guid = os.environ['GUID']
    require(re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', guid))
    jwt = signed()
    require(api('/app', jwt)['slug'] == 're8ch-enterprise-delivery')
    install = api('/repos/' + DEST + '/installation', jwt)
    require(install['account']['id'] == 334604670)
    access = api('/app/installations/' + str(int(install['id'])) + '/access_tokens', jwt,
                 {'repository_ids': [1435935941], 'permissions': {'actions': 'write', 'contents': 'read'}})
    token = access['token']
    try:
        ref = 'collaboration-' + guid
        runs = api(WORKFLOW + '/runs?per_page=100', token)['workflow_runs']
        if any(run['display_title'].endswith(ref) and run['actor']['id'] == 354557845 for run in runs):
            print('Already dispatched', ref)
            return
        wf = api('/repos/' + DEST + '/contents/.github/workflows/agent-town-task.yml?ref=main', token)
        require(b'!startsWith(inputs.run_ref, \'collaboration-\')' in base64.b64decode(wf['content']))
        result = api(WORKFLOW + '/dispatches', token, {'ref':'main', 'return_run_details':True,
            'inputs':{'run_ref':ref,'agent_ref':'pulsar-redshift','source_url':URL,'source_repository':SOURCE,
                      'task_ref':'github:' + SOURCE + ':499','task_title':'AT-007b927-05'}})
        print('Dispatch accepted', ref, result.get('workflow_run_id'))
    finally:
        api('/installation/token', token, method='DELETE')


if __name__ == '__main__':
    {'receipt': receipt, 'dispatch': dispatch}[sys.argv[1]]()
