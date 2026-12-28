"""Single protected-main process. Do not log target metadata or error payloads."""
import base64
from contextlib import contextmanager
import json
import os
import re
import subprocess
import time
from central import api, need, scan

APPS = {
    'DELIVERY': (5684175, {'contents':'read','actions':'read','pull_requests':'write'}),
    'COLLABORATION': (5684186, {'issues':'read'}),
}

def targets(raw):
    rows=json.loads(raw)
    need(type(rows) is list and 1<=len(rows)<=3,'target count')
    names,ids=set(),set()
    for row in rows:
        need(type(row) is dict and set(row)=={'repo','id','pin'},'target schema')
        name,rid,pin=row['repo'],row['id'],row['pin']
        need(re.fullmatch('[A-Za-z0-9][A-Za-z0-9._-]{0,99}',name) and
             type(rid) is int and rid>0 and re.fullmatch('[a-f0-9]{40}',pin),'target values')
        need(name.lower() not in names and rid not in ids,'duplicate target')
        names.add(name.lower())
        ids.add(rid)
    return rows

def jwt(app_id,key):
    # RS256 through the runner's OpenSSL. The PEM is neither an argument nor a file.
    b64=lambda x:base64.urlsafe_b64encode(x).rstrip(b'=')
    now=int(time.time())
    claims={'iat':now-60,'exp':now+480,'iss':str(app_id)}
    data=b'.'.join([b64(b'{"alg":"RS256","typ":"JWT"}'),b64(json.dumps(claims).encode())])
    read,write=os.pipe()
    with os.fdopen(read,'rb') as reader:
        with os.fdopen(write,'wb') as writer:
            need(0<len(key)<4000,'invalid key length')
            writer.write(key.encode('ascii'))
        sig=subprocess.run(['/usr/bin/openssl','dgst','-sha256','-sign','/dev/fd/'+str(read)],
            input=data,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,pass_fds=(reader.fileno(),),
            check=True,env={},timeout=10).stdout
    return (data+b'.'+b64(sig)).decode()

@contextmanager
def installation(role,key,target):
    appid,rights=APPS[role]
    owner=api(jwt(appid,key))
    info=owner('/repos/re8ch/'+target['repo']+'/installation')
    need(info['app_id']==appid and info['target_type']=='Organization'
         and info['account']['login']=='re8ch' and info['suspended_at'] is None,'installation')
    for name,level in rights.items():
        need(info['permissions'].get(name) in (level,'write'),'insufficient app permission')
    result=owner('/app/installations/'+str(int(info['id']))+'/access_tokens',
                 {'repository_ids':[target['id']],'permissions':dict(rights)})
    scoped=api(result['token'])
    try:
        effective=dict(result['permissions'])
        need(effective.pop('metadata','read')=='read' and effective==rights,'permission drift')
        scope=scoped('/installation/repositories?per_page=2')
        need(scope['total_count']==1 and len(scope['repositories'])==1,'scope')
        repo=scope['repositories'][0]
        need(repo['id']==target['id'] and repo['full_name']=='re8ch/'+target['repo'],'repository identity')
        yield scoped
    finally:
        scoped('/installation/token',method='DELETE')

def trusted_wake(event):
    issue,comment=event['issue'],event['comment']
    return (event['action']=='created' and event['repository']['id']==1367237854
            and issue['number']==6019 and issue['id']==7320394400 and 'pull_request' not in issue
            and comment['body']=='8i-delivery-wake-v1' and comment['created_at']==comment['updated_at']
            and all(u['id']==368531144 and u['type']=='Bot' and u['login']=='8i-agent[bot]'
                    for u in (event['sender'],comment['user'])))


def main():
    need(os.environ.get('GITHUB_REPOSITORY_ID')=='1367237854'
         and os.environ.get('GITHUB_REF')=='refs/heads/main'
         and os.environ.get('GITHUB_REF_PROTECTED')=='true'
         and os.environ.get('GITHUB_EVENT_NAME') in ('schedule','workflow_dispatch','issue_comment'),'context')
    if os.environ['GITHUB_EVENT_NAME']=='issue_comment':
        with open(os.environ['GITHUB_EVENT_PATH'],encoding='utf-8') as source:
            need(os.environ.get('GITHUB_ACTOR')=='8i-agent[bot]' and trusted_wake(json.load(source)),'wake')
    raw=os.environ.pop('CENTRAL_DRAFT_TARGETS')
    if not raw:
        print('No targets configured. Delivery is inactive.')
        return 0
    config=targets(raw)
    keys={name:os.environ.pop(name+'_KEY') for name in APPS}
    failed=False
    for target in config:
        try:
            with installation('DELIVERY',keys['DELIVERY'],target) as delivery, \
                 installation('COLLABORATION',keys['COLLABORATION'],target) as issues:
                scan(target,delivery,issues)
        except Exception:
            failed=True
    return 1 if failed else 0

if __name__=='__main__':
    try:
        status=main()
    except Exception:
        status=1
    if status: print('Delivery verification failed. Review the authorized source workflow privately.')
    raise SystemExit(status)
