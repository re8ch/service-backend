"""Fixed initial publisher completion receipts; GitHub credentials stay on the runner."""
import argparse
import base64
import json
import hashlib
import os
import re
import subprocess
import tempfile
import urllib.request
from pathlib import Path

from cluster_transport import NoRedirect

REPOSITORY = 're8ch/service-backend'
REPOSITORY_ID = 1367237854
WORKFLOW = '.github/workflows/platform-root-bootstrap.yml'
RECEIPT_WORKFLOW = '.github/workflows/platform-root-publisher-receipt.yml'
ISSUER = 'https://token.actions.githubusercontent.com'
TYPE = 'https://re8ch.com/attestations/platform-root-publisher-result/v1'
PROFILES = ('initial-pillars-identity','initial-receipt-namespace','initial-receipt-writer','initial-invocation-rest-access','initial-catalog-approval-access','initial-catalog-invocation-access','initial-customer-catalog-access','initial-catalog-image-guard','initial-catalog-image-guard-r5','initial-catalog-group-retire-r2','initial-catalog-group-restore','initial-catalog-native-mcp-access','initial-eighti-catalog-supplier-access','initial-certificate-placement','initial-invocation-certificate','initial-eighti-plugin-route','initial-eighti-receipts','initial-eighti-invocation-tls','initial-eighti-openapi-access','initial-eighti-metered-access','initial-eighti-resolver-access','initial-harbor-dispatch-access','initial-harbor-session-access','initial-harbor-review-access','initial-harbor-membership-access','initial-eighti-publish-access', 'initial-eighti-install-input', 'initial-eighti-inbox-v1-access', 'initial-eighti-hive-v1-access', 'initial-eighti-hive-v2-access','initial-eighti-mesh-v1-access','initial-eighti-renew-v1-access','initial-eighti-peer-v1-access','initial-eighti-maildiag-v1-access','initial-eighti-mailcheck-v1-access', 'initial-eighti-install-v2-access', 'initial-eighti-install-access', 'initial-receiver-membership', 'initial-billing-provider-access', 'initial-agent-channel-access', 'initial-oauth-client-repair','initial-workload-executor-access','initial-workload-images-access','initial-personal-network','initial-merchant-origins','initial-merchant-social','initial-merchant-relay','initial-kubevirt-foundation','initial-kubevirt-operator','initial-kubevirt-placement','initial-kubevirt-install','initial-catalog-desktop-access','initial-desktop-bindings','initial-vnc-network','initial-pilot-ingress','initial-tenant-schema','initial-tenant-revert','initial-tenant-cap','initial-tenant-undo','initial-pilot-online','initial-pilot-offline','initial-pilot-retire','initial-vnc-access','initial-direct-relay','initial-meta-wed2c','initial-merchant-web','initial-merchant-metricool','initial-merchant-assets','initial-merchant-signin','initial-merchant-workspaces','initial-merchant-identity-egress','initial-merchant-exposure-limit','initial-personal-database','initial-centurion-owner-access','initial-centurion-retire-access','initial-agent-enrollment-access','initial-node-device-access','initial-sign-in-feedback-access','initial-resource-tree-access','initial-siren-payment-guard', 'initial-siren-payment-targets', 'initial-siren-writer-space', 'initial-siren-writer-account', 'initial-source-custody-space', 'initial-source-custody-access', 'initial-source-broker-access', 'initial-source-entry-access', 'initial-public-exposure-access','initial-steel-trial-access','initial-merchant-runtime-access','initial-merchant-console-v2','initial-merchant-console-v3','initial-merchant-console-v4','initial-merchant-cloud','initial-steel-trial-runtime','initial-merchant-pair', 'initial-input-auth-egress', 'initial-siren-provider', 'initial-nuclio-observer','initial-input-grant-access','initial-siren-preflight-access','initial-agent-key-access','initial-tenant-agent-migrations','initial-centurion-r640','initial-centurion-image','initial-centurion-proxy','initial-centurion-rpc','initial-penrose-source-r2', 'initial-siren-score', 'initial-siren-placement','initial-merchant-quota', 'initial-siren-proof-v2', 'initial-siren-retire-score', 'initial-siren-retire-capacity', 'initial-siren-controller-source', 'initial-siren-proof', 'initial-siren-capacity', 'initial-siren-admit','initial-tenant-workload-account','initial-eclipse-access','initial-reader-certificate','initial-reader-storage','initial-reader-seed','initial-siren-settlement','initial-reader-runtime','initial-eclipse-create','initial-installation-reviewer', 'initial-identity-supplier-transfer', 'initial-penrose-authentication', 'initial-journal-install', 'initial-projection-consumer',
            'initial-projection-controller', 'initial-broker-network', 'initial-conformance-crd-handoff', 'initial-identity-cli-access', 'initial-user-hub-access','initial-agent-town-codex-access','initial-cube-egress-maintenance-access','initial-authentication-config-handoff','initial-agent-town-immutable-oidc-subject','initial-agent-custody-route-access','initial-tenant-api-cube-access','initial-cube-network-activation-access','initial-network-customer-artifact','initial-tenant-api-aurora-key-read','initial-agent-runtime-metadata-read','initial-agent-town-egress-access','initial-cube-network-activation-r2-access','initial-cube-network-activation-r3-access','initial-agent-town-pump-custody-access','initial-agent-town-pump-api-egress','initial-agent-event-route-state')
PROFILES += ('initial-registry-promotion', 'initial-compocv-processor-access', 'initial-farseer-access')
REGISTRY = 'ghcr.io/re8ch/service-backend-release/platform-root-'

from independent_runtime_bootstrap import PROFILES as INDEPENDENT_RUNTIME_PROFILES
PROFILES += tuple(INDEPENDENT_RUNTIME_PROFILES)
from receiver_initial import PROFILES as RECEIVER_PROFILES
PROFILES += tuple(RECEIVER_PROFILES)


def bindings(profile, digest, revision, publisher_run):
    if (profile not in PROFILES or not isinstance(digest, str) or not re.fullmatch(r'sha256:[0-9a-f]{64}', digest)
            or not isinstance(revision, str) or not re.fullmatch(r'[0-9a-f]{40}', revision)
            or not re.fullmatch(r'[1-9][0-9]*', str(publisher_run))):
        raise ValueError('exact fixed profile, digest, source and publisher run required')
    return {'profile': profile, 'artifactDigest': digest, 'sourceRevision': revision,
            'publisherRun': str(publisher_run)}


def validate_run(value, publisher_run):
    if (value.get('id') != int(publisher_run) or value.get('repository', {}).get('id') != REPOSITORY_ID
            or value.get('repository', {}).get('full_name') != REPOSITORY
            or value.get('head_repository', {}).get('id') != REPOSITORY_ID
            or value.get('head_branch') != 'main' or value.get('path') != WORKFLOW
            or value.get('event') != 'workflow_dispatch' or value.get('status') != 'completed'
            or value.get('conclusion') != 'success'
            or value.get('display_title') not in {'platform-root-bootstrap / '+p for p in PROFILES}
            or type(value.get('run_attempt')) is not int
            or value['run_attempt'] < 1 or not re.fullmatch(r'[0-9a-f]{40}', value.get('head_sha', ''))):
        raise ValueError('publisher must be the completed successful fixed main workflow run')
    return value


def github(path, *, token=None, open_url=None):
    token = token or os.environ.get('GITHUB_TOKEN')
    if not token:
        raise ValueError('authenticated runner GitHub token required')
    opener = open_url or urllib.request.build_opener(NoRedirect()).open
    request = urllib.request.Request('https://api.github.com/repos/'+REPOSITORY+path,
        headers={'Authorization': 'Bearer '+token, 'Accept': 'application/vnd.github+json',
                 'X-GitHub-Api-Version': '2022-11-28'})
    with opener(request, timeout=30) as response:
        data = response.read(1024*1024+1)
    if len(data) > 1024*1024:
        raise ValueError('GitHub response exceeds fixed bound')
    return json.loads(data)


def publication(profile, digest, revision, publisher_run, run_attempt):
    result = bindings(profile, digest, revision, publisher_run)
    if type(run_attempt) is not int or run_attempt < 1:
        raise ValueError('positive publisher run attempt required')
    return {**result, 'schemaVersion': TYPE, 'repository': REPOSITORY,
            'repositoryId': REPOSITORY_ID, 'workflow': WORKFLOW,
            'ref': 'refs/heads/main', 'event': 'workflow_dispatch', 'runAttempt': run_attempt}


def completed_predicate(run, directory):
    validate_run(run, str(run['id']))
    directory = Path(directory)
    files = list(directory.iterdir())
    if len(files) != 1 or files[0].name != 'publication.json' or files[0].is_symlink() or not files[0].is_file() or files[0].stat().st_size > 16384:
        raise ValueError('exact bounded publication.json artifact required')
    value = json.loads(files[0].read_text())
    expected = publication(value.get('profile'), value.get('artifactDigest'), run['head_sha'], str(run['id']), run['run_attempt'])
    if value != expected or run['display_title'] != 'platform-root-bootstrap / '+expected['profile']:
        raise ValueError('publication proof does not match completed run/source/profile/digest')
    return {**expected, 'status': 'completed', 'conclusion': 'success',
            'headRepositoryId': REPOSITORY_ID, 'receiptWorkflow': RECEIPT_WORKFLOW}


def promotion_policy(run, evidence, branch):
    proof = completed_predicate(run, evidence)
    commit = branch.get('commit', {})
    if (proof['profile'] != 'initial-registry-promotion' or branch.get('name') != 'main'
            or branch.get('protected') is not True or commit.get('sha') != proof['sourceRevision']
            or commit.get('commit', {}).get('verification', {}).get('verified') is not True):
        raise ValueError('a current signed protected main registry publication is required')
    policy = {'repository': REPOSITORY, 'workflow': '.github/workflows/compocv-processor-promotion.yml',
              'workflowSha': proof['sourceRevision'], 'environment': 'production'}
    return {'apiVersion': 'v1', 'kind': 'ConfigMap',
            'metadata': {'namespace': 'tenant-infrastructure', 'name': 'registry-promotion-policy'},
            'data': {'policy.json': json.dumps(policy, sort_keys=True)}}


def source_signature_args(profile, digest, revision):
    bindings(profile, digest, revision, '1')
    return ['cosign', 'verify', '--certificate-identity',
            'https://github.com/'+REPOSITORY+'/'+WORKFLOW+'@refs/heads/main',
            '--certificate-oidc-issuer', ISSUER, '--certificate-github-workflow-sha', revision,
            REGISTRY+profile+'@'+digest]


def verify_unsigned_compiled_payload(profile, digest, revision, *, run=subprocess.run):
    """Recover an interrupted first signature only for exact clean-source bytes."""
    from platform_root_initial import verified_source
    from platform_root_bootstrap import compile_profile
    verified_source(revision, '1', run=run)
    with tempfile.TemporaryDirectory(prefix='publisher-signature-recovery-') as directory:
        expected = Path(directory) / 'compiled'
        observed = Path(directory) / 'published'
        observed.mkdir()
        compile_profile(profile, expected)
        run(['gitops', 'artifact', 'pull', 'oci://'+REGISTRY+profile+'@'+digest,
             '--output', str(observed)], check=True, text=True, capture_output=True)
        names = {'release.bundle', 'bundle-metadata.json'}
        if {p.name for p in observed.iterdir()} != names:
            raise ValueError('unsigned published payload inventory differs; no signing attempted')
        for name in names:
            candidate = observed / name
            if candidate.is_symlink() or not candidate.is_file() or candidate.read_bytes() != (expected / name).read_bytes():
                raise ValueError('unsigned published payload differs from clean source; no signing attempted')


def ensure_source_signature(profile, digest, revision, *, run=subprocess.run):
    """Sign cached bytes only when cosign explicitly reports no source-matching signature."""
    args = source_signature_args(profile, digest, revision)
    result = run(args, text=True, capture_output=True)
    if result.returncode:
        message = result.stderr.lower()
        if not any(reason in message for reason in ('no matching signatures', 'no signatures found')):
            raise ValueError('source signature verification failed; no signing attempted')
        # A reused payload must already have a valid original publisher signature.
        # A failed current-SHA check alone never grants authority to sign arbitrary bytes.
        original_args = args[:]
        index = original_args.index('--certificate-github-workflow-sha')
        del original_args[index:index+2]
        try:
            original = run(original_args, text=True, capture_output=True, check=True)
        except subprocess.CalledProcessError as error:
            if 'no signatures found' not in (error.stderr or '').lower():
                raise ValueError('original signature verification failed; no signing attempted') from error
            verify_unsigned_compiled_payload(profile, digest, revision, run=run)
        else:
            original_claims = json.loads(original.stdout)
            if not any(c.get('critical', {}).get('identity', {}).get('docker-reference') == REGISTRY+profile
                       and c.get('critical', {}).get('image', {}).get('docker-manifest-digest') == digest for c in original_claims):
                raise ValueError('existing publisher signature subject differs; no signing attempted')
        run(['cosign', 'sign', '--yes', REGISTRY+profile+'@'+digest], check=True)
        result = run(args, text=True, capture_output=True, check=True)
    claims = json.loads(result.stdout)
    if not any(c.get('critical', {}).get('identity', {}).get('docker-reference') == REGISTRY+profile
               and c.get('critical', {}).get('image', {}).get('docker-manifest-digest') == digest for c in claims):
        raise ValueError('source signature subject differs')


def verify_completed_receipt(profile, oci_digest, revision, publisher_run, command):
    expected = bindings(profile, oci_digest, revision, publisher_run)
    result = command(['cosign', 'verify-attestation', '--type', TYPE,
        '--certificate-identity', 'https://github.com/'+REPOSITORY+'/'+RECEIPT_WORKFLOW+'@refs/heads/main',
        '--certificate-oidc-issuer', ISSUER, REGISTRY+profile+'@'+oci_digest], timeout=120)
    # cosign versions emit a JSON array or one DSSE envelope per line.
    try:
        envelopes = json.loads(result.stdout)
        if isinstance(envelopes, dict):
            envelopes = [envelopes]
    except json.JSONDecodeError:
        envelopes = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    matching = []
    for envelope in envelopes:
        statement = json.loads(base64.b64decode(envelope.get('payload', ''), validate=True))
        predicate = statement.get('predicate', {})
        if (statement.get('_type') != 'https://in-toto.io/Statement/v0.1'
                or statement.get('predicateType') != TYPE
                or statement.get('subject') != [{'name': REGISTRY+profile, 'digest': {'sha256': oci_digest[7:]}}]):
            continue
        wanted = {**publication(profile, oci_digest, revision, str(publisher_run), predicate.get('runAttempt')),
                  'status': 'completed', 'conclusion': 'success', 'headRepositoryId': REPOSITORY_ID,
                  'receiptWorkflow': RECEIPT_WORKFLOW}
        if predicate == wanted and all(predicate.get(k) == v for k, v in expected.items()):
            canonical = json.dumps(predicate, sort_keys=True, separators=(',', ':')).encode()
            matching.append({**predicate, 'receiptPredicateDigest': 'sha256:'+hashlib.sha256(canonical).hexdigest()})
    if matching:
        return min(matching, key=lambda value: (value['runAttempt'], value['receiptPredicateDigest']))
    raise ValueError('successful source-bound publisher completion receipt required')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=['publication', 'select', 'predicate', 'ensure-signature', 'promotion-policy'])
    parser.add_argument('--profile', choices=PROFILES)
    parser.add_argument('--digest')
    parser.add_argument('--revision')
    parser.add_argument('--run')
    parser.add_argument('--attempt', type=int)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--run-file', type=Path)
    parser.add_argument('--evidence', type=Path)
    args = parser.parse_args()
    if args.command == 'publication':
        value = publication(args.profile, args.digest, args.revision, args.run, args.attempt)
    elif args.command == 'promotion-policy':
        value = promotion_policy(json.loads(args.run_file.read_text()), args.evidence, github('/branches/main'))
    elif args.command == 'ensure-signature':
        ensure_source_signature(args.profile, args.digest, args.revision)
        return
    elif args.command == 'select':
        if not re.fullmatch(r'[1-9][0-9]*', args.run or ''):
            raise ValueError('exact publisher run required')
        value = validate_run(github('/actions/runs/'+args.run), args.run)
        name = 'platform-root-publication-'+args.run+'-'+str(value['run_attempt'])
        artifacts = github('/actions/runs/'+args.run+'/artifacts?per_page=100')
        found = [a for a in artifacts.get('artifacts', []) if a.get('name') == name]
        if (len(found) != 1 or found[0].get('expired') or not 0 < found[0].get('size_in_bytes', 0) <= 65536
                or found[0].get('workflow_run', {}).get('id') != int(args.run)
                or found[0].get('workflow_run', {}).get('head_sha') != value['head_sha']
                or found[0].get('workflow_run', {}).get('repository_id') != REPOSITORY_ID
                or found[0].get('workflow_run', {}).get('head_repository_id') != REPOSITORY_ID):
            raise ValueError('completed run has no unique bounded structured publication artifact')
        print('artifact='+name)
    else:
        value = completed_predicate(json.loads(args.run_file.read_text()), args.evidence)
    if not args.output:
        raise ValueError('fixed output file required')
    args.output.write_text(json.dumps(value, sort_keys=True)+'\n')


if __name__ == '__main__':
    main()
