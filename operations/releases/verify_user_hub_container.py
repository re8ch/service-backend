"""Verify one prepared User Hub image locally; never writes to a cluster."""
import argparse
import hashlib
import json
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path


def verify(image, context, *, fixture_base=False):
    context=Path(context).resolve()
    evidence=json.loads((context/'payload-evidence.json').read_text())
    name='user-hub-payload-'+uuid.uuid4().hex[:12]
    with tempfile.TemporaryDirectory(prefix='user-hub-legacy-overlay-') as temporary:
        stale=Path(temporary)/'old';stale.write_text('STALE OVERLAY MUST NOT BE SERVED')
        args=['docker','run','-d','--rm','--name',name,'--platform','linux/amd64','--read-only',
              '--user','101:101','--cap-drop','ALL','--security-opt','no-new-privileges',
              '--tmpfs','/var/cache/nginx:rw,uid=101,gid=101','--tmpfs','/var/run/nginx:rw,uid=101,gid=101',
              '-p','127.0.0.1::8080','-v',str(stale)+':/usr/share/nginx/html/index.html:ro',
              '-v',str(stale)+':/usr/share/nginx/html/platform-users.js:ro']
        if fixture_base:
            # Source-only local regression uses the pinned base without building
            # an image. Production workflow verifies the actual published image.
            args+=['-v',str(context/'public')+':'+evidence['webroot']+':ro',
                   '-v',str(context/'nginx.conf')+':/etc/nginx/conf.d/default.conf:ro',
                   '-v',str(context/'nginx-main.conf')+':/etc/nginx/nginx.conf:ro']
        args.append(image)
        subprocess.run(args,check=True,capture_output=True)
        try:
            address=subprocess.check_output(['docker','port',name,'8080/tcp'],text=True).strip()
            origin='http://'+address
            for _ in range(100):
                try:
                    with urllib.request.urlopen(origin+'/healthz',timeout=.5) as response:
                        if response.read()==b'ok\n':break
                except (OSError,urllib.error.URLError):time.sleep(.1)
            else:raise ValueError('prepared User Hub container did not become healthy')
            for path,expected in evidence['files'].items():
                with urllib.request.urlopen(origin+'/'+urllib.parse.quote(path),timeout=5) as response:
                    body=response.read()
                if 'sha256:'+hashlib.sha256(body).hexdigest()!=expected:
                    raise ValueError('container static file differs from validated payload')
            with urllib.request.urlopen(origin+'/',timeout=5) as response:
                if 'sha256:'+hashlib.sha256(response.read()).hexdigest()!=evidence['indexDigest']:
                    raise ValueError('container root differs from content-versioned index')
            with urllib.request.urlopen(origin+'/app.js?v='+evidence['appDigest'][7:19],timeout=5) as response:
                if 'sha256:'+hashlib.sha256(response.read()).hexdigest()!=evidence['appDigest'] or 'max-age=3600' not in response.headers.get('Cache-Control',''):
                    raise ValueError('container asset cache/version response differs')
            for path in ['/unreviewed-spa-path','/auth/v1/token']:
                try:urllib.request.urlopen(origin+path,timeout=5)
                except urllib.error.HTTPError as error:
                    if error.code==404:continue
                raise ValueError('container must not invent SPA or authentication API fallbacks')
        finally:
            subprocess.run(['docker','rm','-f',name],check=True,capture_output=True)
    return {'filesVerified':len(evidence['files']),'preparedTreeDigest':evidence['preparedTreeDigest'],
            'legacyOverlayServed':False,'health':'ok'}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image',required=True)
    parser.add_argument('--context',required=True,type=Path)
    parser.add_argument('--fixture-base',action='store_true')
    args=parser.parse_args()
    print(json.dumps(verify(args.image,args.context,fixture_base=args.fixture_base),sort_keys=True))


if __name__=='__main__':main()
