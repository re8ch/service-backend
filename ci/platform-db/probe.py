"""Run authenticated RPCs against only the ephemeral gateway."""
import base64
import hashlib
import hmac
import json
import os
import sys
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

product, phase = sys.argv[1:]
rpc = {'8i': 'my_agent_directory', 'user-hub': 'my_organizations',
       're8ch': 'verify_active_org_cluster_binding', 'biziops': 'billing_wallets'}[product]


def encode(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=')


def call(name, actor):
    uid = '00000000-0000-4000-8000-00000000000' + str(actor)
    role = 'payment_app_ro' if product == 'biziops' else 'authenticated'
    claims = dict(role=role, sub=uid, org_ref='org-a' if actor == 1 else 'org-b',
                  org_role='owner', org_membership_state='active', exp=int(time.time())+90)
    body = encode(b'{"alg":"HS256","typ":"JWT"}') + b'.' + encode(json.dumps(claims).encode())
    sig = hmac.digest(os.environ['PGRST_JWT_SECRET'].encode(), body, hashlib.sha256)
    token = (body+b'.'+encode(sig)).decode()
    args = {'biziops': dict(p_actor=uid, p_tenants=[]), 're8ch': dict(p_cluster_ref='demo')}
    payload = {} if name == 'baseline' else args.get(product, {})
    req = Request('http://127.0.0.1:39001/rpc/'+name, json.dumps(payload).encode(),
                  {'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=3) as res:
            return res.status, json.load(res)
    except HTTPError as error:
        return error.code, json.load(error)


def ready(name):
    for _ in range(80):
        try:
            status, data = call(name, 1)
            if status == 200:
                return data
            if status not in (404, 503):
                raise RuntimeError((status, data))
        except URLError:
            pass
        time.sleep(.2)
    raise TimeoutError(name)


assert ready('baseline') == 1
if phase == 'before':
    status, data = call(rpc, 1)
    assert status == 404 and data['code'] == 'PGRST202', (status, data)
else:
    allowed = ready(rpc)
    status, other = call(rpc, 2)
    if product == 're8ch':
        assert allowed['orgRef'] == 'org-a' and status == 403 and other['code'] == '42501'
    elif product == 'biziops':
        assert len(allowed['wallets']) == 1 and allowed['wallets'][0]['balance'] == 42
        assert status == 200 and other['wallets'] == []
    else:
        field, value = ('agent_ref', 'pilot') if product == '8i' else ('tenant_ref', 'org-a')
        assert len(allowed) == 1 and allowed[0][field] == value and status == 200 and other == []
print(product, rpc, phase, 'PASS')
