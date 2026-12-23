import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'operations/releases'))
import siren_empty_recovery as repair


def target(name):
    uid, rv = repair.PINS[name]
    return dict(apiVersion='v1', kind='ConfigMap' if name == repair.STATE else 'Secret', type='Opaque',
                metadata=dict(name=name, namespace='payments', uid=uid, resourceVersion=rv,
                              annotations=dict(repair.ANNOTATIONS)))


@pytest.mark.parametrize('field', ['data','stringData','binaryData','type','immutable','uid',
                                    'resourceVersion','labels','annotations','ownerReferences',
                                    'deletionTimestamp','namespace','name','finalizers'])
def test_reject_drift(field):
    item = target('siren-paypal-live')
    (item if field in ('data','stringData','binaryData','type','immutable') else item['metadata'])[field] = {'unexpected': True}
    with pytest.raises(ValueError):
        repair.verify(item, 'siren-paypal-live')


@pytest.mark.parametrize('apply',[False, True])
def test_pinned_metadata_only(apply):
    patches = []
    def command(args):
        if args[1]=='get':
            return SimpleNamespace(stdout=json.dumps(target(args[3])))
        assert args[1:3] == ['patch','secret']
        assert ('--dry-run=server' in args) != apply
        obj = target(args[3])
        patch = json.loads(args[args.index('-p')+1])
        assert '--type=merge' in args
        assert patch == {'metadata': {'uid':obj['metadata']['uid'],
                                      'resourceVersion':obj['metadata']['resourceVersion'],
                                      'annotations':dict.fromkeys(repair.ANNOTATIONS)}}
        del obj['metadata']['annotations']
        patches.append(args[3])
        return SimpleNamespace(stdout=json.dumps(obj))
    uids = {'core/'+target(n)['kind']+'/payments/'+n: v[0] for n,v in repair.PINS.items()}
    assert len(repair.check(SimpleNamespace(command=command),uids,apply=apply))==3
    assert patches == ['siren-paypal-live','siren-stripe-live']
