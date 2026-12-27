"""Check a disposable, disconnected test pair using the operator's Mac keychain."""
from pathlib import Path
import json
import subprocess
import re

signer = Path.home() / 'Library/Application Support/RE8CH/Commerce/merchant-sign'
origin = 'http://127.0.0.1:18761'

def call(path, status, *, headers=None, post=False):
    args = ['docker','exec','-i','steel-1542-a','curl','-sS','-i','-K','-', 'http://127.0.0.1:8765/'+path]
    lines = ['header = "Host: 127.0.0.1:18761"']
    if post:
        lines += ['request = "POST"', f'header = "Origin: {origin}"']
    for name,value in (headers or {}).items():
        lines.append(f'header = "{name}: {value}"')
    result = subprocess.run(args,input='\n'.join(lines)+'\n',text=True,check=True,capture_output=True).stdout
    head,body = result.split('\n\n',1)
    assert int(head.split()[1]) == status, (path,head.splitlines()[0])
    return head,body

call('desk',403)
challenge = json.loads(call('challenge',200)[1])['challenge']
proof = subprocess.run([signer],input=challenge+'\n',text=True,capture_output=True,check=True).stdout.strip()
call('login',403,post=True,headers={'x-proof':'invalid'})
head,_ = call('login',200,post=True,headers={'x-proof':proof})
call('login',403,post=True,headers={'x-proof':proof})
auth = {'Cookie':re.search(r'Set-Cookie: ([^;]+)',head)[1]}
html = call('desk',200,headers=auth)[1]
auth['x-workspace'] = re.search(r"'x-workspace':'([^']+)'",html)[1]
view = json.loads(call('view',200,post=True,headers=auth)[1])
assert len(view['data']) > 500
call('logout',200,post=True,headers=auth)
call('view',403,post=True,headers=auth)
print('PASS: operator signature, rejection, replay protection, screenshot, logout')
