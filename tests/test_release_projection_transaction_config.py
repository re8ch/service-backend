import importlib.util
from pathlib import Path
import sys

import pytest

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'operations/releases'))
spec=importlib.util.spec_from_file_location('compile_release_projection_transaction',ROOT/'operations/releases/compile_release_projection_transaction.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
from dependency_closure import canonical,digest,Resolver
from transaction_consumer import consumer_expectation


def test_real_sandbox_config_uses_only_real_source_hashes_and_readonly_producers():
    graph,profiles=module.compile_profiles(ROOT,'a'*40,'sha256:'+'b'*64)
    nodes={n['kind']:n for n in graph['nodes'].values()}
    assert nodes['consumer-schema']['valueDigest']==digest((ROOT/module.PROBE).read_bytes())
    assert nodes['renderer']['valueDigest']==digest((ROOT/'operations/releases/unified_bundle.py').read_bytes())
    assert consumer_expectation(graph)=={'kind':'release-projection','schemaHash':nodes['consumer-schema']['valueDigest'][7:]}
    assert profiles['authority']['source']=='live-object' and profiles['root-seed']['source']=='live-object'
    assert nodes['authority']['valueDigest']==digest(canonical(profiles['authority']['projection']))
    assert nodes['permission-schema']['valueDigest']==digest(canonical(profiles['permission-schema']['schema']))
    assert any(c['allowed'] is False for c in profiles['permission-schema']['schema']['checks'])
    predicate=profiles['migration-schema']['predicate']
    assert predicate['applicable'] is False and predicate['contractDigest']==nodes['contract']['valueDigest']
    assert nodes['migration-schema']['valueDigest']==digest(canonical(predicate))
    assert all('observedAt' not in profile and 'permitted' not in profile and 'driftFree' not in profile for profile in profiles.values())
    lock=Resolver(lambda key:canonical(graph['nodes'][key])).resolve(graph['selectedContract'],'sha256:'+'c'*64,graph['scope'])
    assert lock['scope']['namespace']=='api-conformance-runners'
    assert {n['kind'] for n in lock['nodes']}=={'contract','authority','root-seed','renderer','runtime-image','permission-schema','migration-schema','consumer-schema'}


@pytest.mark.parametrize('revision,binding',[('HEAD','sha256:'+'b'*64),('a'*40,'current')])
def test_generator_requires_immutable_references(revision,binding):
    with pytest.raises(ValueError):module.compile_profiles(ROOT,revision,binding)
