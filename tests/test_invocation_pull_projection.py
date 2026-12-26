import base64
import copy
import importlib.util
import json
from pathlib import Path
import time
import pytest
import yaml

ROOT = Path(__file__).parents[1]
PATH = ROOT / 'operations/releases/tenant-platform-bootstrap/invocation-pull-credential'
spec = importlib.util.spec_from_file_location('invocation_pull_projection', PATH / 'project.py')
p = importlib.util.module_from_spec(spec)
spec.loader.exec_module(p)
MARKER = 'fixture-confidential-never-return'


class Kube:
    def __init__(self):
        self.docs = {}
        self.patches = 0
        self.fail_target = False
        for document in [*yaml.safe_load_all((PATH / 'resources.yaml').read_text()), p.broker_seed(), p.target_seed()]:
            if document['kind'] != 'Secret': continue
            document['metadata'].update(uid=document['metadata']['name']+'-uid', resourceVersion='1')
            if document.get('stringData'):
                document['data'] = {k: base64.b64encode(v.encode()).decode() for k, v in document.pop('stringData').items()}
            self.docs[(document['metadata']['namespace'], document['metadata']['name'])] = document
    def get(self, plural, name, namespace, api):
        assert plural == 'secrets' and api == 'api/v1'
        return copy.deepcopy(self.docs[(namespace, name)])
    def patch(self, plural, name, body, namespace, api):
        assert plural == 'secrets' and api == 'api/v1'
        assert (namespace, name) in self.docs
        if self.fail_target and name == p.TARGET_NAME: raise RuntimeError('fixture-target-unavailable')
        current = self.docs[(namespace, name)]
        if body['metadata']['resourceVersion'] != current['metadata']['resourceVersion']: raise RuntimeError('conflict')
        current['metadata'].setdefault('annotations', {}).update(body['metadata'].get('annotations', {}))
        current.setdefault('data', {}).update({k: base64.b64encode(v.encode()).decode() for k, v in body.get('stringData', {}).items()})
        current['metadata']['resourceVersion'] = str(int(current['metadata']['resourceVersion']) + 1)
        self.patches += 1
        return copy.deepcopy(current)


class Harbor:
    base_url = 'https://registry.re8ch.com/api/v2.0'
    def __init__(self): self.created = 0; self.disabled = []; self.extra_permission = False
    def create_robot(self, project, name, permission, duration, description):
        assert (project, permission, duration) == ('image', 'pull', 30)
        self.created += 1
        self.description = description
        return {'id': 17, 'name': 'fixture-native-robot'}, MARKER
    def robot(self, robot_id):
        assert robot_id == 17
        actions = [{'resource': 'repository', 'action': 'list'}, {'resource': 'repository', 'action': 'pull'}]
        if self.extra_permission: actions.append({'resource': 'repository', 'action': 'push'})
        return {'id': 17, 'description': self.description, 'disable': False, 'level': 'project',
                'expires_at': int(time.time()) + 30*86400,
                'permissions': [{'namespace': 'image', 'access': actions}]}
    def probe_robot_credential(self, user, password, project):
        assert password == MARKER and project == 'image'
    def disable_robot(self, robot_id, disabled): self.disabled.append(robot_id)


def test_native_plan_apply_replay_never_returns_material():
    kube, client = Kube(), Harbor()
    plan = p.execute(kube, None, 'operation-3780')
    assert kube.patches == 0 and client.created == 0
    result = p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert result['state'] == 'ready' and client.created == 1
    again = p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert again['credentialRef'] == result['credentialRef'] and client.created == 1
    assert MARKER not in json.dumps([plan, result, again])


def test_cas_drift_or_unmanaged_target_rejected_before_creation():
    kube, client = Kube(), Harbor()
    plan = p.execute(kube, None, 'operation-3780')
    kube.docs[(p.TARGET_NAMESPACE, p.TARGET_NAME)]['metadata']['resourceVersion'] = '2'
    with pytest.raises(PermissionError): p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert client.created == 0
    kube.docs[(p.TARGET_NAMESPACE, p.TARGET_NAME)]['metadata']['labels'] = {}
    with pytest.raises(PermissionError): p.execute(kube, None, 'operation-3780')


def test_wrong_scope_disables_new_native_credential():
    kube, client = Kube(), Harbor(); client.extra_permission = True
    plan = p.execute(kube, None, 'operation-3780')
    with pytest.raises(RuntimeError): p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert client.disabled == [17]


def test_persisted_credential_projection_failure_resumes_without_new_robot():
    kube, client = Kube(), Harbor(); kube.fail_target = True
    plan = p.execute(kube, None, 'operation-3780')
    with pytest.raises(RuntimeError): p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert client.created == 1 and client.disabled == []
    kube.fail_target = False
    assert p.execute(kube, client, 'operation-3780', True, plan['planHash'])['state'] == 'ready'
    assert client.created == 1


def test_role_limits_and_seed_has_no_usable_auth():
    docs = list(yaml.safe_load_all((PATH / 'resources.yaml').read_text()))
    role = next(d for d in docs if d['kind'] == 'Role')
    assert role['rules'] == [{'apiGroups': [''], 'resources': ['secrets'], 'resourceNames': [p.TARGET_NAME], 'verbs': ['get', 'patch']}]
    target = p.target_seed()
    assert not any(d.get('data') or d.get('stringData') for d in docs if d['kind'] == 'Secret')
    assert json.loads(target['stringData']['.dockerconfigjson']) == {'auths': {}}


def test_source_persistence_failure_revokes_new_robot():
    kube, client = Kube(), Harbor()
    plan = p.execute(kube, None, 'operation-3780')
    original = kube.patch
    def failed(plural, name, body, namespace, api):
        if name == p.BROKER_NAME and body.get('stringData'): raise RuntimeError(MARKER)
        return original(plural, name, body, namespace, api)
    kube.patch = failed
    with pytest.raises(RuntimeError) as error:
        p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert MARKER not in str(error.value)
    assert client.disabled == [17]
    assert not kube.docs[(p.BROKER_NAMESPACE, p.BROKER_NAME)].get('data')


def test_reserved_uncertainty_does_not_create_duplicate_native_robot():
    kube, client = Kube(), Harbor()
    source = kube.docs[(p.BROKER_NAMESPACE, p.BROKER_NAME)]
    source['metadata']['annotations'] = {p.PREFIX + 'state': 'reserved'}
    plan = p.execute(kube, None, 'operation-3780')
    with pytest.raises(RuntimeError): p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert client.created == 0


def test_replay_cannot_replace_different_target_uid():
    kube, client = Kube(), Harbor()
    plan = p.execute(kube, None, 'operation-3780')
    p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    kube.docs[(p.TARGET_NAMESPACE, p.TARGET_NAME)]['metadata']['uid'] = 'replacement-uid'
    with pytest.raises(PermissionError): p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert client.created == 1


def test_registry_authority_mismatch_is_rejected_before_native_mutation():
    kube, client = Kube(), Harbor()
    plan = p.execute(kube, None, 'operation-3780')
    client.base_url = 'https://foreign.invalid/api/v2.0'
    with pytest.raises(PermissionError): p.execute(kube, client, 'operation-3780', True, plan['planHash'])
    assert client.created == 0 and kube.patches == 0


def test_producer_network_is_exact_service_account_and_apiserver_tls_only():
    policy = yaml.safe_load((PATH / 'apiserver-egress.yaml').read_text())
    assert policy['apiVersion'] == 'cilium.io/v2'
    assert policy['metadata']['namespace'] == 'supabase-billing'
    assert policy['spec'] == {
        'endpointSelector': {'matchLabels': {'io.cilium.k8s.policy.serviceaccount': 'tenant-invocation-credential-rotator'}},
        'egress': [{'toEntities': ['kube-apiserver'], 'toPorts': [{'ports': [
            {'port': '443', 'protocol': 'TCP'}, {'port': '6443', 'protocol': 'TCP'}]}]}]}
    # A namespace change, selector widening, extra endpoint/CIDR or port must
    # fail this exact boundary rather than silently grant other producers.
    assert 'ingress' not in policy['spec'] and 'toCIDR' not in json.dumps(policy)
