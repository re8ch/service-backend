import copy
import pytest
from test_authentication_config_handoff import Fake, base
import authentication_config_handoff as h
import platform_root_initial as initial
from unified_bundle import digest, validate_schema


def fixture(monkeypatch):
    monkeypatch.setattr(h, 'STATE', h.profile_state(h.SUPPLIER_PROFILE))
    e = Fake()
    cm = e.live[h.NAME]
    cm['metadata']['uid'] = h.IMMUTABLE_CM_UID
    cm['metadata']['annotations'][h.ANNOTATION] = h.SUPPLIER_OLD_REVISION
    cm['data'][h.KEY] = h.FROZEN_SOURCE.read_text()
    for owner in cm['metadata']['managedFields']:
        owner['manager'] = h.MANAGER
    admission = base()
    admission.update(profile=h.SUPPLIER_PROFILE, approvalRef='issue://re8ch/service-backend/4544',
                     inventory=[h.CM_ID, 'core/ConfigMap/'+h.NAMESPACE+'/'+h.STATE])
    return e, admission


def test_exact_owner_handoff_and_single_mutation(monkeypatch, tmp_path):
    h.validate_supplier_source()
    validate_schema(initial.contract(h.SUPPLIER_PROFILE), 'release-contract.schema.json')
    e, admission = fixture(monkeypatch)
    ds = copy.deepcopy(e.live[h.DAEMONSET])
    plan = h.prepare(e, admission, 'b'*40, h.SUPPLIER_PROFILE)
    assert plan['authenticationHandoff']['oldDataDigest'] == h.SUPPLIER_BASELINE
    result = h.execute(e, plan, initial.contract(h.SUPPLIER_PROFILE), tmp_path, h.SUPPLIER_PROFILE)
    assert result['authenticationMutation']
    assert e.live[h.NAME]['data'][h.KEY] == h.desired_object(h.SUPPLIER_PROFILE)['data'][h.KEY]
    assert e.live[h.NAME]['data']['other'] == 'preserved'
    assert e.live[h.DAEMONSET] == ds
    assert h.prepare(e, admission, 'b'*40, h.SUPPLIER_PROFILE) == plan
    h.execute(e, plan, initial.contract(h.SUPPLIER_PROFILE), tmp_path, h.SUPPLIER_PROFILE)
    assert e.writes.count('authentication-patch') == 1


@pytest.mark.parametrize('fault', ['uid', 'revision', 'data', 'owner', 'source'])
def test_wrong_baseline_never_writes(monkeypatch, fault):
    e, admission = fixture(monkeypatch)
    cm = e.live[h.NAME]
    if fault == 'uid': cm['metadata']['uid'] = 'replaced'
    elif fault == 'revision': cm['metadata']['annotations'][h.ANNOTATION] = 'unknown'
    elif fault == 'data': cm['data'][h.KEY] += '\n'
    elif fault == 'owner': cm['metadata']['managedFields'][0]['manager'] = 'unknown'
    else:
        original = h.desired_object
        def altered(profile=h.PROFILE):
            value = original(profile)
            value['data'][h.KEY] += '\n'
            return value
        monkeypatch.setattr(h, 'desired_object', altered)
    with pytest.raises(ValueError): h.prepare(e, admission, 'b'*40, h.SUPPLIER_PROFILE)
    assert not e.writes
