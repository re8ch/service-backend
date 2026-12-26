#!/usr/bin/env python3
"""Prepare bounded, reviewable enrollment; never creates identities or sessions."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys
import uuid

ROOT=Path(__file__).resolve().parent
SCHEMA='re8ch-agent-town-enrollment/v1'

class Rejected(ValueError):pass

def need(value):
    if not value:raise Rejected('fixed fifty-agent enrollment boundary rejected')

def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':')).encode()
def digest(value):return 'sha256:'+hashlib.sha256(canonical(value)).hexdigest()
def identifier(value):
    need(isinstance(value,str));need(str(uuid.UUID(value))==value)
    return value

def roster():
    value=json.loads((ROOT/'roster.json').read_text())
    need(value['schemaVersion']==1 and value['organizationRef']=='re8ch' and value['maxAgents']==50)
    rows=value['agents'];need(len(rows)==50)
    for key in ('handle','agentRef','email','displayName'):need(len({r[key] for r in rows})==50)
    counts={g:sum(r['group']==g for r in rows) for g in ('original','geology','weather','ocean','biosphere')}
    need(all(n==10 for n in counts.values()))
    for r in rows:
        need(re.fullmatch('[a-z]+',r['handle']) and r['agentRef']=='centurion-'+r['handle'] and r['email']==r['handle']+'@re8ch.com')
        need(r['displayName']=='Centurion '+r['handle'].capitalize())
        need(r['retained']==(r['group']=='original'))
        need(('existingBinding' in r)==r['retained'])
    return value

def private_inventory(path):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW)
    with os.fdopen(fd,'rb') as stream:
        meta=os.fstat(stream.fileno())
        need(stat.S_ISREG(meta.st_mode) and meta.st_uid==os.geteuid() and stat.S_IMODE(meta.st_mode)==0o600 and meta.st_nlink==1 and meta.st_size<=256*1024)
        raw=stream.read(256*1024+1);need(len(raw)<=256*1024)
    value=json.loads(raw)
    need(set(value)=={'schemaVersion','organizationRef','accounts'} and value['schemaVersion']==1 and value['organizationRef']=='re8ch')
    need(isinstance(value['accounts'],list) and len(value['accounts'])<=50)
    known={r['agentRef']:r for r in roster()['agents']};seen=set();users=set();runtimes=set();providers=set()
    for row in value['accounts']:
        need(set(row)=={'agentRef','userId','email','active','emailConfirmed','memberships','runtime'})
        ref=row['agentRef'];need(ref in known and ref not in seen);seen.add(ref)
        need(row['email']==known[ref]['email'] and type(row['active']) is bool and type(row['emailConfirmed']) is bool)
        user=identifier(row['userId']);need(user not in users);users.add(user)
        memberships=row['memberships'];need(set(memberships)<= {'re8ch','admin'})
        for org,member in memberships.items():
            need(set(member)=={'active','role'} and type(member['active']) is bool and member['role'] in {'member','admin'})
        rt=row['runtime']
        if rt is not None:
            need(set(rt)=={'runtimeUID','providerSandboxId','ownerOrganizationRef','agentManaged','generation','evidenceDigest'})
            rid=identifier(rt['runtimeUID']);provider=rt['providerSandboxId']
            need(rid not in runtimes and isinstance(provider,str) and re.fullmatch('[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}',provider) and provider not in providers)
            runtimes.add(rid);providers.add(provider)
            need(rt['ownerOrganizationRef']=='re8ch' and rt['agentManaged'] is True and type(rt['generation']) is int and rt['generation']>0)
            need(re.fullmatch('sha256:[a-f0-9]{64}',rt['evidenceDigest']))
        old=known[ref].get('existingBinding')
        if old:
            need(user==old['userId'])
            if rt:need(rt['runtimeUID']==old['runtimeUID'] and provider==old['providerSandboxId'])
    return value

def prepare(inventory):
    wanted=roster();actual={r['agentRef']:r for r in inventory['accounts']};rows=[]
    for r in wanted['agents']:
        account=actual.get(r['agentRef']);missing=[]
        if account is None:missing=['account','re8ch-membership','admin-membership','runtime-binding']
        else:
            if not account['active'] or not account['emailConfirmed']:missing.append('confirmed-active-account')
            for org in ('re8ch','admin'):
                member=account['memberships'].get(org)
                if not member or not member['active'] or member['role']!='admin':missing.append(org+'-membership')
            if account['runtime'] is None:missing.append('runtime-binding')
        rows.append({'agentRef':r['agentRef'],'retained':r['retained'],'blocking':missing,
                     'bindingCommitment':digest(account) if account else None})
    result={'schemaVersion':SCHEMA,'rosterCommitment':digest(wanted),'inventoryCommitment':digest(inventory),
            'maxAgents':50,'preparedCount':sum(not r['blocking'] for r in rows),'agents':rows,
            'productionMutation':False,'runtimeReady':False,'normalSessionVerified':False,'toolsVerified':False,
            'requires':['reviewed canonical target enrollment','own normal managed session grant','per-agent private custody','normal renewal and revoke tests','actual tools and task result evidence']}
    result['planHash']=digest(result)
    return result

def candidate(inventory,approved):
    plan=prepare(inventory);need(plan['preparedCount']==50 and plan['planHash']==approved)
    # This private candidate is input to the next signed source review, not SQL
    # execution, session minting, a model credential or permission to deploy.
    return {'schemaVersion':SCHEMA,'planHash':approved,'rosterCommitment':plan['rosterCommitment'],
            'targets':[{'agentRef':r['agentRef'],'userId':r['userId'],'email':r['email'],
                        'runtimeUID':r['runtime']['runtimeUID'],'providerSandboxId':r['runtime']['providerSandboxId'],
                        'runtimeEvidenceDigest':r['runtime']['evidenceDigest']} for r in inventory['accounts']],
            'productionMutation':False,'requiresSignedSourceReview':True}

def write_private(path,value):
    # Never overwrite another operation's evidence or follow an output symlink.
    fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    with os.fdopen(fd,'wb') as stream:
        stream.write(canonical(value)+b'\n');stream.flush();os.fsync(stream.fileno())

def main():
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['validate-roster','plan','candidate']);parser.add_argument('--inventory');parser.add_argument('--output');parser.add_argument('--approved-plan-hash')
    args=parser.parse_args();roster()
    if args.action=='validate-roster':print(json.dumps({'agents':50,'retained':10,'new':40,'rosterCommitment':digest(roster())}));return
    need(args.inventory and args.output)
    inventory=private_inventory(args.inventory)
    value=prepare(inventory) if args.action=='plan' else candidate(inventory,args.approved_plan_hash)
    write_private(args.output,value)
    print(json.dumps({'action':args.action,'artifactCommitment':digest(value),'productionMutation':False}))

if __name__=='__main__':
    try:main()
    except Exception:print('fixed fifty-agent enrollment preparation refused',file=sys.stderr);raise SystemExit(1) from None
