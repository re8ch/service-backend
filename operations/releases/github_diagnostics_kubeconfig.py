"""Materialize an ephemeral observer kubeconfig for the reviewed self cluster."""
import base64
import ssl
import json
import os
import urllib.parse
import urllib.request
from pathlib import Path


def main():
    policy = json.loads(os.environ['DIAGNOSTICS_BINDINGS'])
    if policy['projectOwner'] != 're8ch' or policy['projectNumber'] != 2:
        raise ValueError('unreviewed evidence destination')
    targets = policy['targets']
    if not targets or any(t['cluster'] != 're8ch' for t in targets):
        raise ValueError('remote diagnostic targets require a reviewed cluster binding')
    parts = urllib.parse.urlsplit(os.environ['ACTIONS_ID_TOKEN_REQUEST_URL'])
    params = dict(urllib.parse.parse_qsl(parts.query))
    params['audience'] = 'https://kube-api.re8ch.com/observer'
    url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(params)))
    req = urllib.request.Request(url, headers={'Authorization':'Bearer ' + os.environ['ACTIONS_ID_TOKEN_REQUEST_TOKEN']})
    with urllib.request.urlopen(req, timeout=15) as response:
        token = json.load(response)['value']
    ca = os.environ['KUBE_API_CA_PEM']
    ssl.create_default_context(cadata=ca)
    encoded_ca = base64.b64encode(ca.encode()).decode()
    config = {'apiVersion':'v1','kind':'Config','clusters':[{'name':'re8ch','cluster':{'server':'https://kube-api.service.re8ch.com','certificate-authority-data':encoded_ca}}],
              'users':[{'name':'observer','user':{'token':token}}],
              'contexts':[{'name':t['context'],'context':{'cluster':'re8ch','user':'observer','namespace':t['namespace']}} for t in targets]}
    path = Path(os.environ['KUBECONFIG'])
    descriptor = os.open(path, os.O_WRONLY|os.O_CREAT|os.O_EXCL, 0o600)
    with os.fdopen(descriptor,'w') as out:
        json.dump(config,out)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Diagnostic observer setup unavailable') from None
