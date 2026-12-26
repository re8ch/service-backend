"""One interrupted empty-target occurrence only. No credential input or create path."""
import json

PLAN = 'sha256:a966517b1cb78592732cb8f2fbe90bf8857987afbcc687f04603a728304efd82'
OPERATION = '6d6d3d12-0610-44eb-b2bc-e1a98bcd0724'
STATE = 'ssa-state-platform-root-initial-siren-payment-targets'
PINS = {
    STATE: ('038f1492-150a-4917-af18-79b3d06f67c9', '342091749'),
    'siren-paypal-live': ('e04d3cfb-3b50-4bbb-a893-9cd1fee905e7', '342091843'),
    'siren-stripe-live': ('b51ac3f9-f59b-4cf7-802b-1a584061d80e', '342091955'),
}
ANNOTATIONS = {
    'delivery.re8ch.com/artifact-digest': 'sha256:bed776f71a533b1e9fd01c678c7f9b094257c684992f6b40bd45ce48770495d2',
    'delivery.re8ch.com/release-id': 'platform-root-initial-siren-payment-targets',
}


def verify(obj, name, cleaned=False):
    meta = obj['metadata']
    uid, rv = PINS[name]
    state = name == STATE
    labels = {'delivery.re8ch.com/authority-domain':'platform-root','delivery.re8ch.com/state':'accepted'} if state else {}
    if (obj.get('apiVersion') != 'v1' or obj.get('kind') != ('ConfigMap' if state else 'Secret')
            or (not state and obj.get('type') != 'Opaque') or obj.get('immutable')
            or any(obj.get(k) for k in ('data', 'stringData', 'binaryData'))
            or meta.get('name') != name or meta.get('namespace') != 'payments'
            or meta.get('uid') != uid or not meta.get('resourceVersion')
            or not cleaned and meta['resourceVersion'] != rv
            or meta.get('labels', {}) != labels
            or any(meta.get(k) for k in ('ownerReferences','finalizers','deletionTimestamp','generateName'))
            or meta.get('annotations', {}) != ({} if cleaned else ANNOTATIONS)):
        raise ValueError('empty target occurrence drift')


def check(executor, uids, *, apply=False):
    evidence = []
    for name, (uid, rv) in PINS.items():
        kind = 'ConfigMap' if name == STATE else 'Secret'
        identity = 'core/' + kind + '/payments/' + name
        if uids.get(identity) != uid:
            raise ValueError('recorded empty target identity drift')
        live = json.loads(executor.command(['kubectl','get',kind,name,'-n','payments','-o','json']).stdout)
        verify(live, name)
        evidence.append({'object':identity,'uid':uid,'resourceVersion':rv})
    for name, (uid, rv) in PINS.items():
        if name == STATE:
            continue
        # A pinned resourceVersion makes the verified empty payload and exact
        # annotation map preconditions of this metadata-only merge.
        patch = {'metadata': {'uid':uid, 'resourceVersion':rv,
                               'annotations':dict.fromkeys(ANNOTATIONS)}}
        args = ['kubectl','patch','secret',name,'-n','payments','--type=merge','-p',json.dumps(patch),'-o','json']
        if not apply:
            args.append('--dry-run=server')
        verify(json.loads(executor.command(args).stdout), name, cleaned=True)
    return evidence
