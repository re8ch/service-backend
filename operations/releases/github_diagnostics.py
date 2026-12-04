"""Bounded GitHub diagnostic intake; admission validates, workers read/reply.

Identity authorization and transports are injected by the existing Robot host.
No payload may contain shell arguments, a destination URL, or arbitrary queries.
"""
import hashlib
import hmac
import json
import re
import uuid

FIELDS = {'schema', 'requestId', 'repository', 'issue', 'cluster', 'namespace', 'job', 'jobUid'}
DNS = re.compile(r'^[a-z0-9](?:[-a-z0-9.]{0,251}[a-z0-9])?$')


def validate(request, bindings):
    if not isinstance(request, dict) or set(request) != FIELDS:
        raise ValueError('invalid diagnostic request fields')
    if request['schema'] != 'github-job-diagnostics/v1':
        raise ValueError('invalid diagnostic schema')
    if str(uuid.UUID(request['requestId'])) != request['requestId']:
        raise ValueError('invalid request identifier')
    if type(request['issue']) is not int or not 1 <= request['issue'] <= 2147483647:
        raise ValueError('invalid issue identifier')
    for field in ('cluster', 'namespace', 'job'):
        if not isinstance(request[field], str) or not DNS.fullmatch(request[field]):
            raise ValueError('invalid target identifier')
    if not isinstance(request['jobUid'], str) or not re.fullmatch(r'[a-zA-Z0-9-]{1,128}', request['jobUid']):
        raise ValueError('invalid Job UID')
    target = bindings.get(request['repository'])
    if not target or (request['cluster'], request['namespace']) not in target:
        raise PermissionError('diagnostic target is not bound to repository')
    return request


def github_hook(raw, headers, secret, bindings, authorize):
    if not secret or len(raw) > 65536:
        raise PermissionError('invalid webhook envelope')
    signature = 'sha256=' + hmac.new(secret, raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, headers.get('X-Hub-Signature-256', '')):
        raise PermissionError('invalid webhook signature')
    delivery = str(uuid.UUID(headers['X-GitHub-Delivery']))
    payload = json.loads(raw)
    if headers.get('X-GitHub-Event') != 'issue_comment' or payload.get('action') != 'created':
        return None
    repository = payload['repository']['full_name']
    issue = payload['issue']
    if 'pull_request' in issue:
        raise PermissionError('diagnostic requests require an Issue')
    comment = payload['comment']
    prefix = '/re8ch-diagnostics '
    if not comment['body'].startswith(prefix):
        return None
    # Never trust author_association or user names supplied in the comment body.
    actor = comment['user']['id']
    if not authorize(repository, actor):
        raise PermissionError('diagnostic requester is not authorized')
    request = json.loads(comment['body'][len(prefix):])
    if request.get('repository') != repository or request.get('issue') != issue['number']:
        raise PermissionError('diagnostic destination mismatch')
    validate(request, bindings)
    return {'delivery': delivery, 'actorId': actor, 'request': request}


def admission(review, bindings):
    request = review['request']
    allowed = False
    if request.get('operation') in {'CREATE', 'UPDATE'}:
        try:
            validate(request['object']['spec'], bindings)
            allowed = True
        except (KeyError, ValueError, TypeError, PermissionError):
            pass
    return {'apiVersion': 'admission.k8s.io/v1', 'kind': 'AdmissionReview',
            'response': {'uid': request['uid'], 'allowed': allowed}}


def execute(request, bindings, read_job, read_events, reply, audit):
    """Read only exact target/UID; public response contains no event bodies."""
    validate(request, bindings)
    try:
        job = read_job(request['cluster'], request['namespace'], request['job'])
        if job['metadata']['uid'] != request['jobUid']:
            raise PermissionError('Job UID mismatch')
        events = read_events(request['cluster'], request['namespace'], request['jobUid'])
        for event in events:
            reference = event.get('regarding', event.get('involvedObject', {}))
            if reference.get('uid') != request['jobUid'] or reference.get('namespace') != request['namespace']:
                raise PermissionError('Event identity mismatch')
        # Detailed evidence remains restricted; public GitHub gets a fixed claim.
        result = 'observed' if events else 'empty'
        audit(request['requestId'], 'read', result)
    except Exception:
        result = 'unavailable'
        audit(request['requestId'], 'read', result)
    marker = '<!-- re8ch-diagnostics:' + request['requestId'] + ' -->'
    body = marker + '\nDiagnostic query: **' + result + '**.\nDetailed Events and Job evidence require the authorized restricted evidence view. This result does not acknowledge log ingestion.'
    reply(request['repository'], request['issue'], marker, body)
    return result


def resolve_public_request(request, repository, issue, policy):
    if not isinstance(request, dict) or set(request) != {'profile', 'requestId'}:
        raise ValueError('public diagnostic queries require an opaque profile')
    profile = next((p for p in policy['targets'] if p.get('profile') == request['profile']), None)
    if not profile:
        raise PermissionError('diagnostic profile denied')
    return {'schema':'github-job-diagnostics/v1','requestId':request['requestId'],
            'repository':repository,'issue':issue,
            **{k:profile[k] for k in ('cluster','namespace','job','jobUid')}}
