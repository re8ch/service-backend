"""Compile the reviewed, same-value retirement overlay before bundle signing."""
from __future__ import annotations
import argparse
import copy
import json
from pathlib import Path
import yaml
from auth_gateway_custody_handoff import policy, container, require
from unified_bundle import canonical, digest
from ssa_executor import atomic_json, load_archive

PROFILE = 'auth-gateway-custody-image-intent-retirement/v1'
DNS_HOSTS = ',db-rw.re8ch.com,db-ro.re8ch.com'
DNS_FOLLOWUP = 'issue://re8ch/service-backend/4321'


def objects(path):
    return [v for v in yaml.safe_load_all(Path(path).read_text()) if v]


def materialize(docs, *, target, retire):
    require(target == 'gateway' and retire is True, 'overlay requires explicit gateway retirement')
    p = policy()
    require(len(docs) == 1 and docs[0].get('apiVersion') == 'apps/v1' and docs[0].get('kind') == 'Deployment' and
            docs[0].get('metadata',{}).get('name') == 're8ch-auth-gateway' and
            docs[0].get('metadata',{}).get('namespace') == 'auth', 'fixed gateway compiler input required')
    require([c['name'] for c in docs[0]['spec']['template']['spec']['containers']] == ['gateway'],
            'fixed gateway container inventory required')
    for expected in p['custodyEnv']:
        require([x for x in container(docs[0]).get('env',[]) if x.get('name') == expected['name']] == [expected],
                'canonical custody reference drifted')
    output = copy.deepcopy(docs)
    env = container(output[0])['env']
    for preserved in p['preservedEnv']:
        found = [item for item in env if item.get('name') == preserved['name']]
        expected = copy.deepcopy(preserved)
        if expected['name'] == 'NO_PROXY':
            expected['value'] += DNS_HOSTS
        require(found == [expected], 'canonical reviewed environment input drifted')
        if preserved['name'] == 'NO_PROXY':
            found[0].clear(); found[0].update(copy.deepcopy(preserved))
    receipt = {'profile':PROFILE, 'mode':'transitional-image-only-retirement', 'target':'gateway',
               'policySha256':digest(canonical(p)), 'canonicalInputSha256':digest(canonical(docs)),
               'transitionalOutputSha256':digest(canonical(output)),
               'preservedEnvironmentNames':[x['name'] for x in p['preservedEnv']],
               'overriddenEnvironmentNames':['NO_PROXY'], 'canonicalDnsFollowup':DNS_FOLLOWUP,
               'canonicalDnsMigrationRequired':True}
    return output, receipt


def verify_receipt(receipt, bundle_bytes, canonical_docs=None):
    _, compiled = load_archive_bytes(bundle_bytes)
    p = policy()
    require(receipt.get('profile') == PROFILE and receipt.get('mode') == 'transitional-image-only-retirement' and
            receipt.get('target') == 'gateway' and receipt.get('policySha256') == digest(canonical(p)) and
            receipt.get('preservedEnvironmentNames') == [x['name'] for x in p['preservedEnv']] and
            receipt.get('canonicalDnsMigrationRequired') is True and
            receipt.get('transitionalOutputSha256') == digest(canonical(compiled)) and
            receipt.get('payloadDigest') == digest(bundle_bytes), 'overlay receipt or compiled payload differs')
    # Reconstruct the exact canonical input from the compiled transitional object;
    # a receipt cannot relabel an unrelated render as the reviewed transition.
    canonical_input = copy.deepcopy(compiled)
    for item in container(canonical_input[0])['env']:
        if item['name'] == 'NO_PROXY':item['value'] += DNS_HOSTS
    rendered, expected = materialize(canonical_input,target='gateway',retire=True)
    require(receipt == {**expected,'payloadDigest':digest(bundle_bytes)} and rendered == compiled,
            'canonical overlay provenance differs')
    if canonical_docs is not None:
        require(digest(canonical(canonical_docs)) == receipt['canonicalInputSha256'], 'reviewed canonical source differs')
    return receipt


def load_archive_bytes(data):
    # Use the existing archive reader, with a local transient file only.
    import tempfile
    with tempfile.TemporaryDirectory(prefix='auth-custody-overlay-') as root:
        path=Path(root)/'release.bundle';path.write_bytes(data)
        return load_archive(path)


def main():
    parser=argparse.ArgumentParser()
    commands=parser.add_subparsers(dest='command',required=True)
    render=commands.add_parser('render')
    render.add_argument('--input',type=Path,required=True);render.add_argument('--output',type=Path,required=True)
    render.add_argument('--receipt',type=Path,required=True);render.add_argument('--target',required=True)
    render.add_argument('--retire',action='store_true')
    bind=commands.add_parser('finalize-receipt')
    bind.add_argument('--metadata',type=Path,required=True);bind.add_argument('--receipt',type=Path,required=True)
    bind.add_argument('--bundle',type=Path,required=True)
    verify=commands.add_parser('verify-receipt')
    verify.add_argument('--receipt',type=Path,required=True);verify.add_argument('--bundle',type=Path,required=True)
    verify.add_argument('--canonical',type=Path,required=True)
    args=parser.parse_args()
    if args.command=='render':
        rendered,receipt=materialize(objects(args.input),target=args.target,retire=args.retire)
        args.output.write_text(yaml.safe_dump_all(rendered,sort_keys=False))
        atomic_json(args.receipt,receipt)
    elif args.command=='finalize-receipt':
        bundle=args.bundle.read_bytes(); metadata=json.loads(args.metadata.read_text())
        require(metadata.get('payloadDigest') == digest(bundle), 'compiled metadata payload differs')
        receipt={**json.loads(args.receipt.read_text()),'payloadDigest':digest(bundle)}
        verify_receipt(receipt,bundle);atomic_json(args.receipt,receipt)
    else:
        verify_receipt(json.loads(args.receipt.read_text()),args.bundle.read_bytes(),objects(args.canonical))

if __name__=='__main__':main()
