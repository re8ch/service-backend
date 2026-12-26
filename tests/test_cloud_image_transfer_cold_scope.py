import hashlib
import json
import os
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def test_cold_proof_fetches_image_graph_without_external_referrer_traversal(tmp_path):
    root = json.dumps({'schemaVersion':2,'mediaType':'application/vnd.oci.image.index.v1+json','manifests':[]},separators=(',',':')).encode()
    digest='sha256:'+hashlib.sha256(root).hexdigest()
    bins=tmp_path/'bin';bins.mkdir()
    oras=bins/'oras'
    oras.write_text('''#!/usr/bin/env python3
import json,os,sys,hashlib
from pathlib import Path
a=sys.argv[1:]
with open(os.environ['TEST_CALLS'],'a') as h:h.write(json.dumps(a)+'\\n')
if a[:2]==['manifest','fetch']:
 print('dial tcp 127.0.0.1:1: connect: connection refused',file=sys.stderr);sys.exit(1)
if a[0]!='cp' or '--recursive' in a:sys.exit(73)
p=Path(a[a.index('--to-oci-layout')+1].rsplit(':',1)[0]);(p/'blobs/sha256').mkdir(parents=True)
raw=os.environ['TEST_INDEX'].encode();d=hashlib.sha256(raw).hexdigest()
(p/'blobs/sha256'/d).write_bytes(raw)
(p/'index.json').write_text(json.dumps({'schemaVersion':2,'manifests':[{'mediaType':'application/vnd.oci.image.index.v1+json','digest':'sha256:'+d,'size':len(raw)}]}))
''');oras.chmod(0o755)
    cosign=bins/'cosign';cosign.write_text('''#!/usr/bin/env python3
import json,os
print(json.dumps([{'critical':{'identity':{'docker-reference':'127.0.0.1:5000/re8ch-cloud-platform'},'image':{'docker-manifest-digest':os.environ['TEST_DIGEST']}}}]))
''');cosign.chmod(0o755)
    calls=tmp_path/'calls';prefix=tmp_path/'cold'
    env={**os.environ,'PATH':str(bins)+os.pathsep+os.environ['PATH'],'RUNNER_TEMP':str(tmp_path),
         'TEST_INDEX':root.decode(),'TEST_DIGEST':digest,'TEST_CALLS':str(calls),'CLOUD_CI_SIGNING_KEY':'fixture'}
    result=subprocess.run(['bash',str(ROOT/'operations/mcp-conformance/cloud-image-transfer.sh'),'prove',
        '127.0.0.1:5000/re8ch-cloud-platform@'+digest,'127.0.0.1:5001/re8ch-cloud-platform',str(prefix)],env=env,text=True,capture_output=True)
    assert result.returncode==0,result.stderr
    proof=json.loads(Path(str(prefix)+'.primary-cold.json').read_text())
    assert proof['digest']==digest and proof['verifiedDescriptors']==proof['blobs']==1
    assert proof['bytes']==len(root) and proof['allBlobHashesVerified'] is True
    assert proof['proofScope']=='image-and-indexed-attestations'
    commands=[json.loads(line) for line in calls.read_text().splitlines()]
    assert len([a for a in commands if a[0]=='cp'])==1
    assert '--recursive' not in next(a for a in commands if a[0]=='cp')
    script=(ROOT/'operations/mcp-conformance/cloud-image-transfer.sh').read_text()
    assert 'oras cp --recursive "${cp_args[@]}" "$source"' in script
    assert 'oras discover "${discover_args[@]}" --format json "$target@$digest"' in script
    assert 'cosign verify "${verify_args[@]}" "$target@$digest"' in script
