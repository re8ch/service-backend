#!/usr/bin/env python3
"""GitHub Actions diagnostic worker. Secrets stay in the runtime environment."""
import json
import os
import subprocess
import sys
import hashlib
import time
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor

from github_diagnostics import validate, resolve_public_request
from job_evidence import EvidenceStore
from job_evidence_logs import receipt, retained_objects


def github(path, body=None):
    args = ['gh', 'api', path]
    if body is not None:
        args += ['--input', '-']
    response = subprocess.run(args, input=json.dumps(body) if body is not None else None,
                              text=True, capture_output=True, timeout=30)
    if response.returncode:
        raise RuntimeError('GitHub diagnostic API unavailable')
    result = json.loads(response.stdout)
    if isinstance(result, dict) and result.get('errors'):
        raise RuntimeError('GitHub diagnostic API rejected')
    return result


def query(document, **variables):
    return github('graphql', {'query': document, 'variables': variables})['data']


def main():
    event = json.loads(Path(os.environ['GITHUB_EVENT_PATH']).read_text())
    repo = os.environ['GITHUB_REPOSITORY']
    if event['repository']['full_name'] != repo or 'pull_request' in event.get('issue', {}):
        raise PermissionError('invalid diagnostic destination')
    if os.environ.get('GITHUB_EVENT_NAME') == 'workflow_dispatch' and os.environ.get('DIAGNOSTICS_REQUEST_FILE'):
        # This path is only for the reviewed local-cluster dispatch experiment.
        if os.environ['GITHUB_ACTOR'] != 'Woomou':
            raise PermissionError('diagnostic experiment actor denied')
        user = github('users/' + os.environ['GITHUB_ACTOR'])
        comment = {'user': user}
        request = json.loads(Path(os.environ['DIAGNOSTICS_REQUEST_FILE']).read_text())
    else:
        comment = github(f"repos/{repo}/issues/comments/{int(event['comment']['id'])}")
        source_issue = github(f"repos/{repo}/issues/{int(event['issue']['number'])}")
        if 'pull_request' in source_issue or comment.get('issue_url') != source_issue['url']:
            raise PermissionError('diagnostic source comment destination mismatch')
        prefix = '/re8ch-diagnostics '
        if not comment['body'].startswith(prefix):
            return
        request = json.loads(comment['body'][len(prefix):])
    policy = json.loads(os.environ['DIAGNOSTICS_BINDINGS'])
    if comment['user']['type'] == 'Bot':
        app_id = (comment.get('performed_via_github_app') or {}).get('id')
        if type(app_id) is not int or app_id not in policy.get('requesterAppIds', []):
            raise PermissionError('diagnostic requester App denied')
    elif comment['user']['type'] == 'User':
        actor = comment['user']['login']
        permission = github(f'repos/{repo}/collaborators/{actor}/permission')['permission']
        if permission not in {'admin', 'maintain', 'write'}:
            raise PermissionError('diagnostic request denied')
    else:
        raise PermissionError('diagnostic requester denied')
    if not os.environ.get('DIAGNOSTICS_REQUEST_FILE'):
        # Public comments carry opaque profile/request IDs, never tenant mappings.
        request = resolve_public_request(request, repo, event['issue']['number'], policy)
    bindings = {repo: {(p['cluster'], p['namespace']) for p in policy['targets']}}
    validate(request, bindings)
    if request['repository'] != repo or request['issue'] != event.get('issue', {'number': 4139})['number']:
        raise PermissionError('diagnostic request destination mismatch')
    selected = next(p for p in policy['targets'] if p['cluster'] == request['cluster'] and p['namespace'] == request['namespace'])
    # Context is reviewed configuration, never an arbitrary caller argument.
    context = selected['context']
    def kube(*args):
        response = subprocess.run(['kubectl', '--context', context, *args, '--request-timeout=10s', '-o', 'json'],
                                  text=True, capture_output=True, timeout=15)
        if response.returncode:
            category = 'authentication' if any(v in response.stderr.lower() for v in ('unauthorized', 'credentials', '401')) else 'forbidden' if 'forbidden' in response.stderr.lower() else 'tls' if 'x509' in response.stderr.lower() else 'not-found' if 'notfound' in response.stderr.lower() or 'not found' in response.stderr.lower() else 'unavailable'
            error = RuntimeError('runtime diagnostic read unavailable')
            error.category = category
            raise error
        if len(response.stdout.encode()) > 1024 * 1024:
            raise RuntimeError('runtime diagnostic read exceeds bound')
        return json.loads(response.stdout)
    project = query('query($owner:String!,$number:Int!){organization(login:$owner){projectV2(number:$number){id public}}}', owner=policy['projectOwner'], number=policy['projectNumber'])['organization']['projectV2']
    if not project or project['public']:
        raise PermissionError('diagnostic evidence destination must be private')
    root = Path(os.environ['RUNNER_TEMP']) / 'github-diagnostics'
    store = EvidenceStore(root / 'evidence.sqlite')
    operation = {'operationId': request['requestId'], 'releaseId': 'github-diagnostics',
                 'target': request['cluster'] + '/' + request['namespace'],
                 'bundle': {'digest': 'sha256:' + hashlib.sha256(json.dumps(request, sort_keys=True).encode()).hexdigest()},
                 'github': {'repository':repo,'workflow':'.github/workflows/github-diagnostics.yml',
                            'commit':os.environ['GITHUB_SHA'],'runId':os.environ['GITHUB_RUN_ID']}}
    # Diagnostic snapshots have no approved release artifact. Never present the
    # request-only binding above as an observed deployment digest to the viewer.
    state = 'unavailable'
    report = {'requestId':request['requestId'],'status':state,'ingestion':'pending'}
    def log_get(path):
        response = subprocess.run(['kubectl', '--context', context, 'get', '--raw', path, '--request-timeout=10s'],
                              text=True, capture_output=True, timeout=15)
        if response.returncode:
            raise RuntimeError('log receipt unavailable')
        return response.stdout
    stage = 'job-read'
    try:
        try:
            retained = retained_objects(log_get, request['namespace'], request['jobUid'])
        except Exception:
            retained = []
        job_deleted = False
        try:
            job = kube('get', 'job', request['job'], '-n', request['namespace'])
        except RuntimeError as error:
            if getattr(error, 'category', None) != 'not-found':
                raise
            job = next((o for o in retained if o['kind']=='Job' and o['metadata']['uid']==request['jobUid'] and o['metadata']['name']==request['job']), None)
            if job is None:
                raise RuntimeError('retained Job unavailable') from None
            job_deleted = True
        if job['metadata']['uid'] != request['jobUid']:
            raise PermissionError('Job UID mismatch')
        key, = store.begin(operation, [job])
        store.observe(key, request['cluster'], request['jobUid'], job, deleted=job_deleted)
        stage = 'pod-read'
        pods = kube('get', 'pods', '-n', request['namespace'], '-l', 'batch.kubernetes.io/controller-uid=' + request['jobUid'], '--chunk-size=100')
        if pods.get('metadata', {}).get('continue') or len(pods['items']) > 64:
            raise RuntimeError('Pod evidence exceeds bound')
        live_uids = {p['metadata']['uid'] for p in pods['items']}
        for pod in retained:
            if pod['kind'] == 'Pod' and pod['metadata']['uid'] not in live_uids:
                store.observe(key, request['cluster'], request['jobUid'], pod)
                store.observe(key, request['cluster'], request['jobUid'], pod, deleted=True)
        for pod in pods['items']:
            store.observe(key, request['cluster'], request['jobUid'], pod)
        def object_events(uid):
            events = kube('get', 'events', '-n', request['namespace'], '--field-selector=involvedObject.uid=' + uid, '--chunk-size=100')
            if events.get('metadata', {}).get('continue') or len(events['items']) > 100:
                raise RuntimeError('Event evidence exceeds bound')
            return events['items']
        stage = 'event-read'
        object_uids = [request['jobUid']] + [p['metadata']['uid'] for p in pods['items']]
        # These independent UID reads never serialize on the deployment path.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for event_group in pool.map(object_events, object_uids):
                for event_row in event_group:
                    store.event(key, request['cluster'], event_row)
        stage = 'log-receipt'
        snapshot = store.read(key, subject='log-receipt', tenant=None, operator=True)
        log_deadline = time.monotonic() + 90
        def attempt_receipt(item):
            uid, attempt = item
            deadline = log_deadline
            delay = 1
            while True:
                result = receipt(log_get, request['namespace'], request['jobUid'], attempt['containers'],
                                 created_at=job['metadata']['creationTimestamp'])
                if result['state'] != 'pending':
                    return uid, result
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return uid, {'state':'failed','category':'no-searchable-records'}
                time.sleep(min(delay, remaining))
                delay = min(delay * 2, 15)
        with ThreadPoolExecutor(max_workers=4) as pool:
            for uid, result in pool.map(attempt_receipt, snapshot['attempts'].items()):
                store.ingest(key, result['state'], pod_uid=uid, stream_ref=result.get('streamRef'), category=result.get('category'))
        if len(snapshot['attempts']) < max(1, (job.get('status', {}).get('failed', 0) or 0) + (job.get('status', {}).get('succeeded', 0) or 0)):
            store.ingest(key, 'failed')
        report = store.read(key, subject='github-' + str(comment['user']['id']), tenant=None, operator=True)
        for field in ('releaseDigest', 'releaseId', 'workflow'):
            report.pop(field, None)
        report['status'] = state = 'observed'
    except Exception as error:
        # Fixed classifications only, never raw responses or command strings.
        report = {'requestId':request['requestId'],'status':'unavailable','ingestion':{'state':'failed','streamRef':None},
                  'failureStage':stage,'failureCategory':getattr(error,'category','projection-or-read-failed')}
    import datetime as dt
    report.setdefault('expiresAt', (dt.datetime.now(dt.timezone.utc) + dt.timedelta(days=14)).isoformat())
    report['requestId'] = request['requestId']
    report['requesterId'] = comment['user']['id']
    report['sourceCommentId'] = event.get('comment', {}).get('id')
    report['queryRunId'] = os.environ['GITHUB_RUN_ID']
    marker = 're8ch-diagnostics-' + request['requestId']
    title = marker
    body = 'Private diagnostic snapshot\n\n```json\n' + json.dumps(report, sort_keys=True, indent=2) + '\n```'
    existing, cursor = None, None
    for _ in range(20):
        entries = query('query($id:ID!,$cursor:String){node(id:$id){... on ProjectV2{items(first:100,after:$cursor){nodes{id content{... on DraftIssue{id title}}} pageInfo{hasNextPage endCursor}}}}}', id=project['id'], cursor=cursor)['node']['items']
        existing = next((r for r in entries['nodes'] if (r.get('content') or {}).get('title') == title), None)
        if existing or not entries['pageInfo']['hasNextPage']:
            break
        cursor = entries['pageInfo']['endCursor']
    else:
        raise RuntimeError('diagnostic Project lookup exceeds bound')
    if existing:
        # A retained snapshot is immutable; a new query needs a new request ID.
        # Never overwrite retained terminal evidence after Pod/Job cleanup.
        raise RuntimeError('diagnostic request already recorded; use a fresh request ID')
    else:
        query('mutation($project:ID!,$title:String!,$body:String!){addProjectV2DraftIssue(input:{projectId:$project,title:$title,body:$body}){projectItem{id}}}', project=project['id'], title=title, body=body)
    # Only fixed status and an authorized private Project link reach the Issue.
    reply_marker = '<!-- ' + marker + ' -->'
    public_body = reply_marker + '\nDiagnostic query: **' + state + '**. Evidence: https://github.com/orgs/' + policy['projectOwner'] + '/projects/' + str(policy['projectNumber']) + '\nLog ingestion: **' + report.get('ingestion', {}).get('state', 'failed') + '**.'
    comments = github(f"repos/{repo}/issues/{request['issue']}/comments?per_page=100")
    if len(comments) == 100:
        raise RuntimeError('diagnostic reply lookup exceeds bound')
    existing_reply = next((c for c in comments if c['user']['type'] == 'Bot' and c['body'].startswith(reply_marker)), None)
    path = f"repos/{repo}/issues/comments/{existing_reply['id']}" if existing_reply else f"repos/{repo}/issues/{request['issue']}/comments"
    # PATCH is explicit; gh --input otherwise uses POST.
    if existing_reply:
        response = subprocess.run(['gh','api','--method','PATCH',path,'--input','-'], input=json.dumps({'body':public_body}), text=True,capture_output=True,timeout=30)
        if response.returncode: raise RuntimeError('diagnostic reply update failed')
    else:
        github(path, {'body':public_body})
    print(json.dumps({'requestId':request['requestId'],'status':state,'reply':'published'}))


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Diagnostic request failed; inspect restricted worker evidence') from None
