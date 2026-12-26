"""Verify the actual public User Hub origin without relaxing release byte identity."""
import hashlib
from concurrent.futures import ThreadPoolExecutor
import json
import time
import urllib.request
from pathlib import Path

LOCK=Path(__file__).resolve().parent/'user-hub/payload-lock.json'
ORIGIN='https://auth.re8ch.com'
USER_AGENT='Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 RE8CH-User-Hub-Release/1.0'


def verify(*,open_url=urllib.request.urlopen,wait=time.sleep,lock_path=LOCK,attempts=24):
    expected=json.loads(Path(lock_path).read_text())['packaging']['criticalFiles']
    expected={**expected,'':expected['index.html']}
    def matches(item):
        path,digest=item
        request=urllib.request.Request(ORIGIN+'/'+path+'?v='+digest[7:19],
            headers={'User-Agent':USER_AGENT,'Cache-Control':'no-cache'})
        try:
            with open_url(request,timeout=5) as response:data=response.read(4*1024*1024+1)
            return 'sha256:'+hashlib.sha256(data).hexdigest()==digest
        except OSError:return False
    # These are bounded public reads; no cluster mutation or shared writer is involved.
    with ThreadPoolExecutor(max_workers=5) as pool:
        for attempt in range(attempts):
            if all(list(pool.map(matches,expected.items()))):return
            if attempt+1<attempts:wait(10)
    raise ValueError('public User Hub bytes do not match the reviewed release; do not report deployment success')


if __name__=='__main__':verify()
