"""Render an immutable watcher layer and a project-local registry publication Job."""
import base64
import gzip
import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile

ROOT = Path(__file__).resolve().parent
NAMESPACE = 're8ch-secretary'
REPO = 'registry.re8ch.com/secretary-system/secretary-system'
BASE = REPO + '@sha256:7101b40a67eac49a6d4cc0045660dd457d42887c5f6491c788ef136adebfd3fb'
CRANE = 'gcr.io/go-containerregistry/crane@sha256:1f968817b95790bed063f71175aa6b8ff879fa17064020415f3e18bb6e6a36e1'


def render():
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w') as archive:
        for module in ('cluster_watcher', 'api', 'read_contract'):
            path = 'app/secretary/' + module + '.py'
            source = (ROOT / path).read_bytes()
            entry = tarfile.TarInfo(path)
            entry.size = len(source)
            archive.addfile(entry, io.BytesIO(source))
    key = hashlib.sha256(output.getvalue()).hexdigest()
    name = 'secretary-publish-' + key[:16]
    layer = gzip.compress(output.getvalue(), mtime=0)
    metadata = dict(namespace=NAMESPACE, name=name)
    config = dict(apiVersion='v1', kind='ConfigMap', metadata=metadata, immutable=True,
                  binaryData={'watcher.tar.gz': base64.b64encode(layer).decode()})
    container = dict(name='publisher', image=CRANE,
        args=['append', '--platform=linux/amd64', '--base', BASE, '--new_layer',
              '/layer/watcher.tar.gz', '--new_tag', REPO + ':watcher-' + key[:16]],
        env=[dict(name='DOCKER_CONFIG', value='/registry')],
        securityContext=dict(readOnlyRootFilesystem=True, allowPrivilegeEscalation=False,
                             capabilities=dict(drop=['ALL'])),
        resources=dict(requests=dict(cpu='50m',memory='64Mi'),limits=dict(cpu='400m',memory='512Mi')),
        volumeMounts=[dict(name=n,mountPath='/'+n,readOnly=True) for n in ('layer','registry')])
    pod = dict(automountServiceAccountToken=False, restartPolicy='Never',
        nodeSelector={'kubernetes.io/hostname':'r640','kubernetes.io/arch':'amd64'},
        securityContext=dict(runAsNonRoot=True,runAsUser=65532,seccompProfile=dict(type='RuntimeDefault')),
        containers=[container], volumes=[
          dict(name='layer',configMap=dict(name=name)),
          dict(name='registry',secret=dict(secretName='harbor-secretary-system-admin',
               items=[dict(key='.dockerconfigjson',path='config.json')]))])
    job = dict(apiVersion='batch/v1',kind='Job',metadata=metadata,
               spec=dict(backoffLimit=0,activeDeadlineSeconds=240,ttlSecondsAfterFinished=600,
                         template=dict(spec=pod)))
    return config,job


if __name__ == '__main__':
    out = Path(sys.argv[1])
    out.mkdir(exist_ok=True)
    for obj in render():
        (out / (obj['kind']+'.json')).write_text(json.dumps(obj,sort_keys=True)+'\n')
