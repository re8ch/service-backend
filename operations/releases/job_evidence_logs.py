"""Read-only receipts from the existing native VictoriaLogs collector.

The caller supplies an authenticated fixed-endpoint GET transport. Never fetch
_msg: arbitrary workload output stays in its authorized telemetry store.
"""
import datetime as dt
import hashlib
import json
import re
from urllib.parse import urlencode

SERVICE = '/api/v1/namespaces/observability-system/services/http:vlsingle-re8ch-logs:9428/proxy/select/logsql/query'
FIELDS = ('_stream_id', 'kubernetes.container_id', 'kubernetes.pod_namespace',
          'kubernetes.pod_labels.batch.kubernetes.io/controller-uid')


def receipt(get, namespace, job_uid, containers, *, created_at, now=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    start = dt.datetime.fromisoformat(created_at.replace('Z', '+00:00'))
    if not start.tzinfo or start > now:
        raise ValueError('invalid log observation window')
    ids = sorted({c.get('containerId') for c in containers if c.get('containerId')})
    if len(ids) > 32 or any(not re.fullmatch(r'(?:containerd|docker|cri-o)://[0-9a-f]{64}', c) for c in ids):
        raise ValueError('invalid container binding')
    terminal = bool(containers) and all(c['state'] in {'terminated', 'waiting'} for c in containers)
    expired = (now - start).total_seconds() > 120
    if not ids:
        return {'state': 'failed' if expired else 'pending', 'category': 'not-started'}
    # Every term is quoted as a JSON string: no caller-supplied LogSQL syntax.
    terms = {'kubernetes.pod_namespace': namespace,
             'kubernetes.pod_labels.batch.kubernetes.io/controller-uid': job_uid}
    expr = '_time:14d ' + ' '.join(k + ':=' + json.dumps(v) for k, v in terms.items())
    expr += ' (' + ' OR '.join('kubernetes.container_id:=' + json.dumps(c) for c in ids) + ')'
    expr += ' | uniq by (' + ', '.join(FIELDS) + ')'
    try:
        raw = get(SERVICE + '?' + urlencode({'query': expr, 'limit': '256'}))
        if len(raw.encode()) > 256 * 1024:
            raise ValueError('log receipt exceeds bound')
        rows = [json.loads(line) for line in raw.splitlines() if line]
        found, streams = set(), set()
        for row in rows:
            if (set(row) - set(FIELDS) or row.get(FIELDS[2]) != namespace
                    or row.get(FIELDS[3]) != job_uid or row.get(FIELDS[1]) not in ids
                    or not re.fullmatch('[0-9a-f]{16,128}', row.get('_stream_id', ''))):
                raise ValueError('log receipt binding mismatch')
            found.add(row[FIELDS[1]])
            streams.add(row['_stream_id'])
        if found == set(ids):
            return {'state': 'acknowledged', 'streamRef': hashlib.sha256(json.dumps(sorted(streams)).encode()).hexdigest()}
        return {'state': 'failed' if terminal and expired else 'pending', 'category': 'no-searchable-records'}
    except Exception:
        return {'state': 'failed', 'category': 'query-unavailable'}


def retained_objects(get, namespace, job_uid):
    """Rehydrate only native projected snapshots; never raw Kubernetes objects."""
    expr = 'signal.type:="job-evidence.snapshot" _time:14d object.metadata.namespace:=' + json.dumps(namespace)
    expr += ' (object.metadata.uid:=' + json.dumps(job_uid) + ' OR ' + ' OR '.join('object.metadata.ownerReferences.'+str(i)+'.uid:='+json.dumps(job_uid) for i in range(8)) + ')'
    expr += ' | sort by (_time) desc | fields _time,type,object.*'
    raw = get(SERVICE + '?' + urlencode({'query':expr,'limit':'256'}))
    if len(raw.encode()) > 1024 * 1024:
        raise ValueError('retained snapshot exceeds bound')
    rows = [json.loads(line) for line in raw.splitlines() if line]
    if len(rows) >= 256:
        raise ValueError('retained snapshot history exceeds bound')
    result = {}
    for row in rows:
        uid = row.get('object.metadata.uid')
        if not uid or uid in result:
            continue
        if row.get('object.metadata.namespace') != namespace:
            raise PermissionError('retained snapshot namespace mismatch')
        obj={'apiVersion':row.get('object.apiVersion'),'kind':row.get('object.kind'),
             'metadata':{'name':row.get('object.metadata.name'),'namespace':namespace,'uid':uid,'creationTimestamp':row.get('object.metadata.creationTimestamp')},'status':{}}
        if obj['kind']=='Job':
            if uid != job_uid:raise PermissionError('retained Job UID mismatch')
            for field in ('failed','succeeded'):
                if 'object.status.'+field in row:obj['status'][field]=int(row['object.status.'+field])
        elif obj['kind']=='Pod':
            owners=[{'kind':'Job','uid':job_uid,'controller':True} for i in range(8) if row.get('object.metadata.ownerReferences.'+str(i)+'.uid')==job_uid and row.get('object.metadata.ownerReferences.'+str(i)+'.kind')=='Job' and str(row.get('object.metadata.ownerReferences.'+str(i)+'.controller')).lower()=='true']
            if not owners:raise PermissionError('retained Pod owner mismatch')
            obj['metadata']['ownerReferences']=owners
            for group in ('containerStatuses','initContainerStatuses'):
                containers=[]
                for i in range(32):
                    prefix='object.status.'+group+'.'+str(i)+'.'
                    if prefix+'name' not in row:continue
                    c={'name':row[prefix+'name'],'containerID':row.get(prefix+'containerID',''),'restartCount':int(row.get(prefix+'restartCount','0')),'state':{}}
                    for mode in ('terminated','running'):
                        fields={k[len(prefix+'state.'+mode+'.'):]:int(v) if k.endswith('.exitCode') else v for k,v in row.items() if k.startswith(prefix+'state.'+mode+'.')}
                        if fields:c['state'][mode]=fields
                    containers.append(c)
                obj['status'][group]=containers
        else:
            raise ValueError('unsupported retained object')
        result[uid]=obj
    if len(result)>65:raise ValueError('retained attempt count exceeds bound')
    return list(result.values())
