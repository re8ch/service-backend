"""One-shot, value-preserving retirement of the reviewed custody image intent.

Only the existing Auth bounded SSA workflow may call this profile. The old Apply
label is used once to relinquish its unchanged image intent, never to change an
image. Update managers, managedFields patches and forced apply are unsupported.
"""
from __future__ import annotations
import argparse
import copy
import json
import re
from pathlib import Path
from ssa_executor import Executor, atomic_json
from unified_bundle import canonical, digest

ROOT = Path(__file__).resolve().parents[2]
POLICY_PATH = ROOT / 'operations/releases/auth-gateway-custody-handoff-policy.json'
IDENTITY = 'apps/Deployment/auth/re8ch-auth-gateway'
OLD = 'bounded-auth-gateway-custody'
NEW = 're8ch-release/auth-gateway-runtime'
JOURNAL = 'ssa-state-auth-gateway-runtime'
KEY = 'custody-image-handoff.json'


def require(ok, message):
    if not ok:
        raise ValueError(message)


def policy():
    p = json.loads(POLICY_PATH.read_text())
    require(p['version'] == 1 and p['object'] == IDENTITY and p['container'] == 'gateway' and
            p['oldManager'] == OLD and p['newManager'] == NEW, 'fixed handoff profile differs')
    require(p['retirement']['approvalRef'] == 'issue://re8ch/service-backend/4317' and
            p['retirement']['originRef'] == 'https://github.com/re8ch/service-backend/issues/3762#issuecomment-7302566853',
            'fixed retirement authority differs')
    return p


def container(v):
    values = [x for x in v['spec']['template']['spec']['containers'] if x['name'] == 'gateway']
    require(len(values) == 1, 'exact gateway container required')
    return values[0]


def entries(v):
    found = {}
    for e in v['metadata'].get('managedFields', []):
        if e.get('subresource'):
            continue
        # Preserve each non-target manager unchanged, including Update entries.
        if e.get('manager') not in {OLD, NEW}:
            continue
        require(e['manager'] not in found, 'ambiguous handoff manager')
        require(e.get('operation') == 'Apply' and e.get('apiVersion') == 'apps/v1' and
                e.get('fieldsType') == 'FieldsV1', 'handoff needs exact Apply ownership')
        found[e['manager']] = e['fieldsV1']
    require(OLD in found, 'old custody owner missing')
    return found


def image_fields(fields):
    return fields.get('f:spec', {}).get('f:template', {}).get('f:spec', {}).get('f:containers', {}).get('k:{"name":"gateway"}', {})


def project(v, fields):
    """Project existing intent, including associative lists; reject other topology."""
    require(isinstance(fields, dict), 'unsupported fieldset')
    if not fields:
        return copy.deepcopy(v)
    if isinstance(v, dict):
        result = {}
        for k, child in fields.items():
            if k == '.':
                require(child == {}, 'unsupported membership field')
                continue
            require(k.startswith('f:') and k[2:] in v, 'fieldset/value mismatch')
            result[k[2:]] = project(v[k[2:]], child)
        return result
    require(isinstance(v, list), 'unsupported fieldset/value shape')
    result = []
    positions = {}
    for k, child in fields.items():
        require(k.startswith('k:'), 'unsupported list ownership topology')
        selector = json.loads(k[2:])
        require(isinstance(selector, dict) and selector, 'invalid list selector')
        match = [item for item in v if isinstance(item, dict) and all(item.get(a) == b for a, b in selector.items())]
        require(len(match) == 1, 'list selector is not unique')
        item = {**project(match[0], child), **selector}
        result.append(item)
        positions[id(item)] = next(i for i,x in enumerate(v) if x is match[0])
    # Env declaration order can affect expansion and the Pod-template hash.
    return sorted(result, key=lambda item: positions[id(item)])


def existing_intent(v, manager):
    found = [e for e in v['metadata'].get('managedFields', [])
             if not e.get('subresource') and e.get('manager') == manager]
    require(len(found) <= 1, 'ambiguous existing Apply manager')
    if not found:
        return {}
    e = found[0]
    require(e.get('operation') == 'Apply' and e.get('fieldsType') == 'FieldsV1', 'existing manager must be Apply')
    return project(v, e['fieldsV1'])


def declared_equal(actual, declared):
    if isinstance(declared, dict):
        return isinstance(actual, dict) and all(k in actual and declared_equal(actual[k], x) for k, x in declared.items())
    if isinstance(declared, list):
        if all(isinstance(x, dict) and isinstance(x.get('name'), str) for x in declared):
            if not isinstance(actual, list):
                return False
            names = [x['name'] for x in declared]
            if len(names) != len(set(names)):
                return False
            live_order = [x.get('name') for x in actual if isinstance(x,dict) and x.get('name') in names]
            return live_order == names and all(sum(isinstance(y,dict) and y.get('name') == x['name'] and
                declared_equal(y,x) for y in actual) == 1 for x in declared)
        return actual == declared
    return actual == declared


def unchanged_owners(v):
    return digest(canonical([{k:e[k] for k in ('manager','operation','apiVersion','fieldsType','fieldsV1') if k in e}
        for e in v['metadata'].get('managedFields', []) if e.get('manager') not in {OLD,NEW}]))


def stable(v):
    metadata = {k: x for k, x in v['metadata'].items() if k not in
                {'uid', 'resourceVersion', 'generation', 'managedFields', 'creationTimestamp'}}
    return digest(canonical({'metadata': metadata, 'spec': v['spec']}))


def read(executor):
    v = json.loads(executor.command(['kubectl', 'get', 'deployment', 're8ch-auth-gateway', '-n', 'auth',
                                   '--show-managed-fields', '-o', 'json']).stdout)
    require(v.get('apiVersion') == 'apps/v1' and v.get('kind') == 'Deployment' and
            v['metadata'].get('name') == 're8ch-auth-gateway' and v['metadata'].get('namespace') == 'auth' and
            v['metadata'].get('uid') and v['metadata'].get('resourceVersion'), 'fixed Deployment missing')
    return v


def classify(v, p):
    fs = entries(v)
    remain = copy.deepcopy(p['oldFieldsV1']); del image_fields(remain)['f:image']
    require(fs[OLD] in (p['oldFieldsV1'], remain), 'old custody fieldset drifted')
    env = container(v).get('env', [])
    for expected in p['custodyEnv'] + p['preservedEnv']:
        require([x for x in env if x.get('name') == expected['name']] == [expected], 'preserved environment drifted')
    require(container(v)['image'] == p['oldImage'], 'current image drifted')
    owners = {e.get('manager') for e in v['metadata'].get('managedFields', [])
              if not e.get('subresource') and 'f:image' in image_fields(e.get('fieldsV1', {}))}
    require(owners <= {OLD, NEW}, 'unexpected image owner')
    if fs[OLD] == p['oldFieldsV1'] and owners == {OLD}:
        return 'original'
    if fs[OLD] == p['oldFieldsV1'] and owners == {OLD, NEW}:
        return 'shared'
    if fs[OLD] == remain and owners == {NEW}:
        return 'released'
    raise ValueError('unrecognized handoff state')


def intent(v, stage, p):
    fs = entries(v)
    if stage == 'share':
        # A partial apply under an existing manager would relinquish its other
        # fields. Preserve its entire existing intent before adding this field.
        value = project(v, fs[NEW]) if NEW in fs else {}
        pods = value.setdefault('spec', {}).setdefault('template', {}).setdefault('spec', {})
        items = pods.setdefault('containers', [])
        gateway = next((c for c in items if c.get('name') == 'gateway'), None)
        if gateway is None:
            gateway = {'name': 'gateway'}; items.append(gateway)
        live_names = [c['name'] for c in v['spec']['template']['spec']['containers']]
        require(len(live_names) == len(set(live_names)) and all(c['name'] in live_names for c in items),
                'unknown container list topology')
        items.sort(key=lambda c: live_names.index(c['name']))
        gateway['image'] = p['oldImage']
        manager = NEW
    else:
        require(stage == 'release' and fs[OLD] == p['oldFieldsV1'], 'exact retired Apply intent required')
        value = project(v, fs[OLD])
        del container(value)['image']
        manager = OLD
    value.update(apiVersion='apps/v1', kind='Deployment')
    value.setdefault('metadata', {}).update(name='re8ch-auth-gateway', namespace='auth',
        uid=v['metadata']['uid'], resourceVersion=v['metadata']['resourceVersion'])
    require('managedFields' not in value['metadata'] and 'status' not in value, 'invalid handoff payload')
    return value, manager


def validate_desired(desired, p):
    require(desired.get('kind') == 'Deployment' and desired['metadata']['name'] == 're8ch-auth-gateway' and
            desired['metadata']['namespace'] == 'auth', 'signed desired target differs')
    image = container(desired)['image']
    require(re.fullmatch(r'ghcr.io/re8ch/service-backend-auth-gateway@sha256:[a-f0-9]{64}', image) and
            image != p['oldImage'], 'new immutable image required')
    env = container(desired).get('env', [])
    for expected in p['custodyEnv'] + p['preservedEnv']:
        require([x for x in env if x.get('name') == expected['name']] == [expected], 'signed desired rolls back preserved env')
    return image


def prepare(executor, desired, source_revision, bundle_digest):
    p = policy(); v = read(executor)
    candidate = copy.deepcopy(desired)
    container(candidate)['image'] = p['oldImage']
    # PodSpec.hostNetwork has an API default of false and its JSON encoding
    # omits false. Interpret only that exact default in the comparison copy;
    # retain original live bytes for hashing, field ownership and dry-run proof.
    observed = copy.deepcopy(v)
    actual_pod = observed['spec']['template']['spec']
    desired_pod = candidate['spec']['template']['spec']
    require(type(actual_pod.get('hostNetwork', False)) is bool and actual_pod.get('hostNetwork', False) is False and
            type(desired_pod.get('hostNetwork', False)) is bool and desired_pod.get('hostNetwork', False) is False,
            'retirement requires non-host-network PodSpec boolean false')
    if 'hostNetwork' in desired_pod and 'hostNetwork' not in actual_pod:
        actual_pod['hostNetwork'] = False
    require(declared_equal(observed['spec'], candidate['spec']) and
            declared_equal(v['metadata'], {k:x for k,x in candidate['metadata'].items() if k not in {'uid','resourceVersion'}}),
            'signed desired changes values beyond the image')
    fs = entries(v)
    if NEW in fs:
        # Normal signed apply must not omit any field already owned by NEW.
        project(candidate, fs[NEW])
    require(re.fullmatch('[a-f0-9]{40}', source_revision) and
            re.fullmatch('sha256:[a-f0-9]{64}', bundle_digest), 'immutable release binding required')
    return {'version': 1, 'object': IDENTITY, 'uid': v['metadata']['uid'], 'beforeHash': stable(v),
            'oldFieldsHash': digest(canonical(entries(v)[OLD])), 'otherOwnersHash': unchanged_owners(v), 'policyHash': digest(canonical(p)),
            'sourceRevision': source_revision, 'bundleDigest': bundle_digest,
            'targetImage': validate_desired(desired, p), 'stage': classify(v, p)}


def execute(executor, plan, desired, local_root, origin_record=None):
    p = policy()
    require(p['retirement']['originRecordAndRetirementReviewed'] is True, 'origin record and retirement review is not approved')
    require(isinstance(origin_record, dict) and origin_record.get('id') == 7302566853 and
            origin_record.get('html_url') == p['retirement']['originRef'] and
            isinstance(origin_record.get('body'), str) and
            digest(origin_record['body'].encode()) == 'sha256:' + p['retirement']['originBodySha256'],
            'original custody record does not match reviewed evidence')
    require(plan['policyHash'] == digest(canonical(p)) and plan['targetImage'] == validate_desired(desired, p),
            'reviewed plan differs')
    root = Path(local_root); root.mkdir(parents=True, exist_ok=True)
    def load():
        cm = json.loads(executor.command(['kubectl', 'get', 'configmap', JOURNAL, '-n', 'auth', '--show-managed-fields', '-o', 'json']).stdout)
        require(cm['metadata'].get('uid') and cm['metadata'].get('resourceVersion'), 'existing release journal required')
        return cm, json.loads(cm.get('data', {}).get(KEY, 'null'))
    cm, progress = load()
    identity = {k: plan[k] for k in ('object','uid','beforeHash','otherOwnersHash','policyHash','sourceRevision','bundleDigest','targetImage')}
    identity['journalUID'] = cm['metadata']['uid']
    confirmed_progress = copy.deepcopy(progress)
    if progress:
        require(progress.get('identity') == identity, 'journal belongs to another plan')
    else:
        require(plan['stage'] == 'original', 'unrecorded partial handoff requires review')
        progress = {'identity': identity, 'phase': 'original', 'pending': None, 'outcome': 'pending'}
    def persist():
        nonlocal cm, confirmed_progress
        fresh, prior = load()
        require(prior == confirmed_progress, 'handoff progress changed concurrently')
        require(fresh['metadata']['uid'] == cm['metadata']['uid'], 'release journal replaced')
        payload = {'apiVersion':'v1','kind':'ConfigMap','metadata':{
            'name':JOURNAL,'namespace':'auth','uid':cm['metadata']['uid'],
            'resourceVersion':fresh['metadata']['resourceVersion']}, 'data': {KEY: canonical(progress).decode()}}
        base = existing_intent(fresh, NEW)
        base.setdefault('data', {}).update(payload['data'])
        base.update(apiVersion='v1', kind='ConfigMap', metadata={**base.get('metadata',{}), **payload['metadata']})
        payload = base
        atomic_json(root / 'custody-handoff.json', progress)
        executor.apply([payload], NEW, dry_run=False, force_objects=set(), require_existing=False)
        cm, observed = load(); require(observed == progress, 'handoff journal outcome unknown')
        confirmed_progress = copy.deepcopy(observed)
    current = read(executor)
    require(current['metadata']['uid'] == plan['uid'] and stable(current) == plan['beforeHash'] and unchanged_owners(current) == plan['otherOwnersHash'], 'target changed')
    state = classify(current, p)
    require(state == progress['phase'] or (progress['pending'] and state == progress['pending']['expected']),
            'unrecorded handoff state requires review')
    if progress['pending']:
        # Ambiguous responses are inspected, never resubmitted automatically.
        require(state == progress['pending']['expected'], 'handoff result_unknown requires review; no replay')
        progress.update(phase=state, pending=None, outcome='confirmed'); persist()
    while state != 'released':
        stage, expected = {'original': ('share','shared'), 'shared': ('release','released')}[state]
        current = read(executor)
        require(current['metadata']['uid'] == plan['uid'] and stable(current) == plan['beforeHash'] and unchanged_owners(current) == plan['otherOwnersHash'] and
                classify(current,p) == state, 'target drift before stage')
        payload, manager = intent(current, stage, p)
        progress.update(pending={'stage':stage,'expected':expected,'requestHash':digest(canonical(payload))},
                        outcome='result_unknown')
        persist()  # Must be durable before the API effect.
        try:
            dry = json.loads(executor.command(['kubectl','apply','--server-side',f'--field-manager={manager}',
                '--dry-run=server','--show-managed-fields=true','-f','-','-o','json'], json.dumps(payload), timeout=120).stdout)
            require(dry['metadata']['uid'] == plan['uid'] and stable(dry) == plan['beforeHash'] and
                    unchanged_owners(dry) == plan['otherOwnersHash'] and classify(dry,p) == expected,
                    'server dry-run predicts non-preserving ownership change')
            executor.apply([payload], manager, dry_run=False, force_objects=set(), require_existing=False)
            observed = read(executor)
            require(observed['metadata']['uid'] == plan['uid'] and stable(observed) == plan['beforeHash'] and unchanged_owners(observed) == plan['otherOwnersHash'] and
                    classify(observed,p) == expected, 'handoff result_unknown; retain journal')
        except Exception:
            atomic_json(root / 'custody-handoff.json', progress)
            raise
        state = expected
        progress.update(phase=state, pending=None, outcome='confirmed'); persist()
    return {'outcome':'released','normalSignedReleaseRequired':True,'runtimeHealthVerified':False,
            'policyHash':plan['policyHash'],'uid':plan['uid']}


def guard_normal_release(executor):
    cm = json.loads(executor.command(['kubectl','get','configmap',JOURNAL,'-n','auth','-o','json']).stdout)
    progress = json.loads(cm.get('data', {}).get(KEY, 'null'))
    if progress is not None:
        require(isinstance(progress, dict) and progress.get('phase') == 'released' and
                progress.get('pending') is None and progress.get('outcome') == 'confirmed' and
                isinstance(progress.get('identity'),dict) and progress['identity'].get('journalUID') == cm['metadata'].get('uid'),
                'unresolved custody handoff blocks normal signed deployment')
        identity = progress['identity']
        keys = {'object','uid','beforeHash','otherOwnersHash','policyHash','sourceRevision','bundleDigest','targetImage','journalUID'}
        require(set(identity) == keys and identity['object'] == IDENTITY and
                isinstance(identity['uid'],str) and bool(identity['uid']) and
                all(isinstance(identity[k],str) and re.fullmatch(r'sha256:[a-f0-9]{64}',identity[k])
                    for k in ('beforeHash','otherOwnersHash','policyHash','bundleDigest')) and
                isinstance(identity['sourceRevision'],str) and re.fullmatch(r'[a-f0-9]{40}',identity['sourceRevision']) and
                isinstance(identity['targetImage'],str) and re.fullmatch(r'ghcr.io/re8ch/service-backend-auth-gateway@sha256:[a-f0-9]{64}',identity['targetImage']),
                'malformed custody retirement proof blocks normal signed deployment')
        p = policy(); current = read(executor); fs = entries(current)
        remaining = copy.deepcopy(p['oldFieldsV1']); del image_fields(remaining)['f:image']
        owners = {e.get('manager') for e in current['metadata'].get('managedFields', []) if not e.get('subresource') and
                  'f:image' in image_fields(e.get('fieldsV1', {}))}
        require(current['metadata']['uid'] == identity['uid'] and identity['policyHash'] == digest(canonical(p)) and
                fs[OLD] == remaining and owners == {NEW}, 'retired target or image ownership changed')
    return {'outcome':'normal-release-allowed'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--objects', type=Path, required=True)
    parser.add_argument('--source-revision', required=True)
    parser.add_argument('--bundle-digest', required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--origin-record', type=Path)
    parser.add_argument('--check-normal-release', action='store_true')
    args = parser.parse_args()
    objects = json.loads(args.objects.read_text()); require(len(objects)==1,'one signed object required')
    executor = Executor()
    if args.check_normal_release:
        require(not args.execute, 'read-only guard cannot execute')
        print(json.dumps(guard_normal_release(executor),sort_keys=True))
        return
    # Existing release journal carries the original plan through runner restarts.
    cm = json.loads(executor.command(['kubectl','get','configmap',JOURNAL,'-n','auth','--show-managed-fields','-o','json']).stdout)
    prior = json.loads(cm.get('data',{}).get(KEY,'null'))
    plan = prepare(executor,objects[0],args.source_revision,args.bundle_digest)
    if prior:
        stored = prior['identity']
        require(all(plan[k] == stored[k] for k in ('object','uid','policyHash','sourceRevision','bundleDigest','targetImage')),
                'prior handoff identity differs')
        plan.update(beforeHash=stored['beforeHash'],stage='original')
    atomic_json(args.state_dir/'custody-handoff-plan.json',plan)
    receipt = json.loads(args.origin_record.read_text()) if args.origin_record else None
    result = execute(executor,plan,objects[0],args.state_dir,receipt) if args.execute else {'outcome':'prepared',**plan}
    print(json.dumps(result,sort_keys=True))

if __name__ == '__main__':
    main()
