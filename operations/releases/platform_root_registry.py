"""Resolve only fixed root-profile content tags; fail closed on registry errors."""
import argparse
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from platform_root_bootstrap import PUBLICATION_PROFILES
from cluster_transport import NoRedirect


def resolve(profile, payload, *, open_url=None):
    if profile not in PUBLICATION_PROFILES or not re.fullmatch(r'sha256:[0-9a-f]{64}', payload):
        raise ValueError('invalid fixed profile or payload digest')
    open_url = open_url or urllib.request.build_opener(NoRedirect()).open
    repository = 're8ch/service-backend-release/platform-root-' + profile
    query = urllib.parse.urlencode({'service': 'ghcr.io', 'scope': 'repository:' + repository + ':pull'})
    auth = base64.b64encode((os.environ['GITHUB_ACTOR'] + ':' + os.environ['GITHUB_TOKEN']).encode()).decode()
    try:
        with open_url(urllib.request.Request('https://ghcr.io/token?' + query,
                headers={'Authorization': 'Basic ' + auth}), timeout=30) as response:
            token = json.load(response)['token']
        tag = 'payload-' + payload.removeprefix('sha256:')
        request = urllib.request.Request('https://ghcr.io/v2/' + repository + '/manifests/' + tag,
            headers={'Authorization': 'Bearer ' + token,
                     'Accept': 'application/vnd.oci.image.manifest.v1+json'}, method='HEAD')
        try:
            with open_url(request, timeout=30) as response:
                result = response.headers.get('Docker-Content-Digest', '')
        except urllib.error.HTTPError as error:
            if error.code == 404:
                return ''
            raise
        if not re.fullmatch(r'sha256:[0-9a-f]{64}', result):
            raise ValueError('invalid registry digest')
        return result
    except Exception:
        raise ValueError('root artifact registry resolution failed; no publish attempted') from None


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--profile', choices=PUBLICATION_PROFILES, required=True)
    parser.add_argument('--payload', required=True)
    args = parser.parse_args()
    print(resolve(args.profile, args.payload))
