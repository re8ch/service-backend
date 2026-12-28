from pathlib import Path
import yaml


def test_centurion_cache_isolated():
    path = Path(__file__).resolve().parents[1] / 'operations/releases/platform-root-seed/centurion-image-cache.yaml'
    deploy, role, binding = yaml.safe_load_all(path.read_text())
    for obj in (deploy, role, binding):
        assert obj['metadata'] == dict(namespace='re8ch-centurion', name='centurion-image-cache')
    spec = deploy['spec']['template']['spec']
    assert spec['nodeSelector'] == {'kubernetes.io/hostname': 'r640'}
    assert spec['automountServiceAccountToken'] is False
    assert not any(spec.get(k) for k in ['volumes','hostNetwork','initContainers','hostPID'])
    container, = spec['containers']
    assert not any(container.get(k) for k in ['env','envFrom','volumeMounts','args'])
    assert container['name'] == 'cache'
    assert container['command'] == ['python3','-I','-c','import time;time.sleep(2147483647)']
    assert role['rules'] == [dict(apiGroups=['apps'], resources=['deployments'],
                                  resourceNames=['centurion-image-cache'], verbs=['get','patch'])]
    assert binding['roleRef']['name'] == role['metadata']['name']
    assert binding['subjects'] == [dict(kind='Group', apiGroup='rbac.authorization.k8s.io',
                                         name='re8ch:release-executor:agent-runtime')]
