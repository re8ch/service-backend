from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
import merchant_pair


def test_private_merchant_pair():
    docs = merchant_pair.objects()
    assert len(docs) == 7
    assert {item['kind'] for item in docs} == {
        'PersistentVolumeClaim', 'Deployment', 'ConfigMap', 'CiliumNetworkPolicy', 'NetworkPolicy'
    }
    net, cnp, ui, *accounts = docs
    assert net['spec']['policyTypes'] == ['Ingress', 'Egress'] and 'ingress' not in net['spec']
    assert ui['immutable']
    external = cnp['spec']['egress'][-1]
    hosts = {d['matchName'] for d in external['toFQDNs']}
    assert hosts == set(external['toPorts'][0]['serverNames'])
    assert 'mms.pinduoduo.com' in hosts and all(h.endswith(('.pddpic.com', '.pinduoduo.com')) for h in hosts)
    assert external['toPorts'][0]['ports'] == [{'port': '443', 'protocol': 'TCP'}]
    for slot, port in [('a', '18761'), ('b', '18762')]:
        claim, deployment = [d for d in accounts if d['metadata']['name'] == 'merchant-' + slot]
        assert claim['spec']['storageClassName'] == 'cephfs-r640'
        assert deployment['spec']['strategy']['type'] == 'Recreate'
        template = deployment['spec']['template']
        assert template['metadata']['labels']['app'] == net['spec']['podSelector']['matchLabels']['app']
        spec = template['spec']
        assert not spec['automountServiceAccountToken']
        assert spec['volumes'][0]['persistentVolumeClaim']['claimName'] == claim['metadata']['name']
        steel, console = spec['containers']
        assert steel['volumeMounts'][0]['mountPath'] == '/app/api/user-data-dir'
        assert all(m['name'] != 'profile' for m in console['volumeMounts'])
        env = {v['name']:v.get('value') for v in console['env']}
        assert env['WORKSPACE'] == slot.upper() and env['LOCAL_PORT'] == port
        assert not env['LITELLM_API_KEY']
        assert steel['lifecycle']['preStop']['exec']['command'] == ['sleep','40']
        assert spec['terminationGracePeriodSeconds'] >= 60
