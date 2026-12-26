"""Expire only Robot-owned, private diagnostic DraftIssue evidence."""
import datetime as dt
import json
import re

TITLE = re.compile(r're8ch-diagnostics-([0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12})$')
PREFIX = 'Private diagnostic snapshot\n\n```json\n'


def expired(content, now):
    match = TITLE.fullmatch(content.get('title', ''))
    if not match or content.get('__typename') != 'DraftIssue' or content.get('creator', {}).get('login') != 're8ch-enterprise-maintenance':
        return False
    body = content.get('body', '')
    if not body.startswith(PREFIX) or not body.endswith('\n```'):
        return False
    try:
        report = json.loads(body[len(PREFIX):-4])
        created = dt.datetime.fromisoformat(content['createdAt'].replace('Z', '+00:00'))
        expiry = dt.datetime.fromisoformat(report['expiresAt'].replace('Z', '+00:00'))
        # Server creation time bounds expiry; forged short-lived production
        # records cannot authorize deletion of any other Project content.
        ttl = dt.timedelta(seconds=60) if report.get('retentionProbe') is True else dt.timedelta(days=14)
        return (created.tzinfo is not None and expiry.tzinfo is not None
                and report.get('requestId', report.get('operationId')) == match[1]
                and expiry >= created + ttl - dt.timedelta(seconds=30)
                and expiry <= created + ttl + dt.timedelta(minutes=10)
                and expiry <= now and created + ttl <= now)
    except (ValueError, KeyError, TypeError):
        return False


def sweep(query, project, *, now=None):
    if project['public']:
        raise PermissionError('diagnostic retention requires private Project')
    now = now or dt.datetime.now(dt.timezone.utc)
    cursor, victims = None, []
    for _ in range(20):
        page = query('query($id:ID!,$cursor:String){node(id:$id){... on ProjectV2{items(first:100,after:$cursor){nodes{id content{__typename ... on DraftIssue{id title body createdAt creator{login}}}} pageInfo{hasNextPage endCursor}}}}}', id=project['id'], cursor=cursor)['node']['items']
        victims.extend((i['id'], i['content']['id']) for i in page['nodes'] if expired(i.get('content') or {}, now))
        if not page['pageInfo']['hasNextPage']:
            break
        cursor = page['pageInfo']['endCursor']
    else:
        raise RuntimeError('retention lookup exceeds bound; no deletion attempted')
    for item, draft in victims[:100]:
        # Erase telemetry before removing membership, even if GitHub retains
        # an inaccessible backing draft after deleteProjectV2Item.
        tombstone = 'Diagnostic evidence expired; retained payload deleted.'
        query('mutation($id:ID!,$body:String!){updateProjectV2DraftIssue(input:{draftIssueId:$id,body:$body}){draftIssue{id body}}}', id=draft, body=tombstone)
        retained = query('query($id:ID!){node(id:$id){... on DraftIssue{body}}}', id=draft)['node']
        if retained['body'] != tombstone:
            raise RuntimeError('diagnostic retention erasure failed')
        result = query('mutation($project:ID!,$item:ID!){deleteProjectV2Item(input:{projectId:$project,itemId:$item}){deletedItemId}}', project=project['id'],item=item)
        if result['deleteProjectV2Item']['deletedItemId'] != item:
            raise RuntimeError('diagnostic retention deletion failed')
    return len(victims[:100])


def main():
    import os
    from github_diagnostics_run import query
    policy=json.loads(os.environ['DIAGNOSTICS_BINDINGS'])
    if policy['projectOwner'] != 're8ch' or policy['projectNumber'] != 2:
        raise PermissionError('unreviewed retention destination')
    project=query('query($owner:String!,$number:Int!){organization(login:$owner){projectV2(number:$number){id public}}}', owner=policy['projectOwner'],number=policy['projectNumber'])['organization']['projectV2']
    if os.environ.get('DIAGNOSTICS_RETENTION_PROBE') == 'true':
        if os.environ.get('GITHUB_EVENT_NAME') != 'workflow_dispatch' or os.environ.get('GITHUB_ACTOR') != 'Woomou':
            raise PermissionError('retention experiment actor denied')
        import uuid, time
        request_id=str(uuid.uuid4())
        report={'requestId':request_id,'retentionProbe':True,'expiresAt':(dt.datetime.now(dt.timezone.utc)+dt.timedelta(seconds=60)).isoformat()}
        body=PREFIX+json.dumps(report)+'\n```'
        created=query('mutation($project:ID!,$title:String!,$body:String!){addProjectV2DraftIssue(input:{projectId:$project,title:$title,body:$body}){projectItem{id content{... on DraftIssue{id createdAt creator{login}}}}}}',project=project['id'],title='re8ch-diagnostics-'+request_id,body=body)['addProjectV2DraftIssue']['projectItem']
        sweep(query,project)
        check=query('query($id:ID!){node(id:$id){... on DraftIssue{body}}}',id=created['content']['id'])['node']
        if check['body'] != body:raise RuntimeError('unexpired diagnostic canary erased')
        deadline=dt.datetime.fromisoformat(created['content']['createdAt'].replace('Z','+00:00'))+dt.timedelta(seconds=62)
        time.sleep(max(0,(deadline-dt.datetime.now(dt.timezone.utc)).total_seconds()))
        deleted=sweep(query,project)
        if deleted < 1:raise RuntimeError('expired diagnostic canary not deleted')
        print(json.dumps({'retention':'verified','unexpiredPreserved':True,'expiredErased':True}))
    else:
        print(json.dumps({'retention':'completed','deleted':sweep(query,project)}))


if __name__ == '__main__':
    main()
