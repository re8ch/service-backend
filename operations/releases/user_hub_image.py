"""Bind one User Hub image to the reviewed validated static payload and configuration."""
import argparse
import base64
import json
import re
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
LOCK=ROOT/'operations/releases/user-hub/payload-lock.json'
REPOSITORY='registry.re8ch.com/auth/user-hub'
WORKFLOW='.github/workflows/user-hub-release.yml'
SIGNER='https://github.com/re8ch/service-backend/'+WORKFLOW+'@refs/heads/main'
ISSUER='https://token.actions.githubusercontent.com'
TYPE='https://re8ch.com/attestations/user-hub-static-payload/v1'


def predicate(lock_path=LOCK):
    lock=json.loads(Path(lock_path).read_text())
    return {'schemaVersion':TYPE,'builderRepository':'re8ch/service-backend','builderWorkflow':WORKFLOW,
            'sourceRepository':lock['repository'],'sourceRevision':lock['revision'],
            'containerVerification':'all-public-files-and-legacy-overlay',
            'validation':lock['validation'],'publicTreeDigest':lock['publicTreeDigest'],**lock['packaging']}


def verify(image, *, run=subprocess.run, lock_path=LOCK):
    if not re.fullmatch(re.escape(REPOSITORY)+r'@sha256:[0-9a-f]{64}',image):
        raise ValueError('fixed immutable User Hub image required')
    run(['cosign','verify','--certificate-identity',SIGNER,'--certificate-oidc-issuer',ISSUER,image],
        check=True,capture_output=True,text=True)
    result=run(['cosign','verify-attestation','--type',TYPE,'--certificate-identity',SIGNER,
                '--certificate-oidc-issuer',ISSUER,image],check=True,capture_output=True,text=True)
    try:
        envelopes=json.loads(result.stdout)
        if isinstance(envelopes,dict):envelopes=[envelopes]
    except json.JSONDecodeError:
        envelopes=[json.loads(line) for line in result.stdout.splitlines() if line.strip()]
    expected=predicate(lock_path)
    for envelope in envelopes:
        statement=json.loads(base64.b64decode(envelope['payload'],validate=True))
        if (statement.get('_type')=='https://in-toto.io/Statement/v0.1' and statement.get('predicateType')==TYPE
                and statement.get('subject')==[{'name':REPOSITORY,'digest':{'sha256':image.split('@sha256:')[1]}}]
                and statement.get('predicate')==expected):
            return expected
    raise ValueError('signed User Hub image does not bind the reviewed payload/configuration')



def resolve(tag, *, run=subprocess.run, lock_path=LOCK):
    lock=json.loads(Path(lock_path).read_text())
    expected=REPOSITORY+':ui-'+lock['revision']+'-'+lock['packaging']['buildConfigDigest'][7:]
    if tag!=expected:
        raise ValueError('only the reviewed source/configuration image tag is resolvable')
    result=run(['docker','buildx','imagetools','inspect',tag,'--format','{{json .Manifest}}'],
               text=True,capture_output=True)
    if result.returncode:
        # No rebuild after authorization, network or unknown registry failures.
        if re.search(r'manifest[_ ]unknown|unexpected status[^\n]*404|: not found\s*$',result.stderr,re.I):
            return ''
        raise ValueError('User Hub registry preflight failed; no build attempted')
    digest=json.loads(result.stdout).get('digest','')
    if not re.fullmatch(r'sha256:[0-9a-f]{64}',digest):
        raise ValueError('registry returned no immutable image digest')
    verify(REPOSITORY+'@'+digest,run=run,lock_path=lock_path)
    return digest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command',choices=['predicate','verify','resolve'])
    parser.add_argument('--image')
    parser.add_argument('--output',type=Path)
    args=parser.parse_args()
    if args.command=='predicate':
        if not args.output:parser.error('predicate output required')
        args.output.write_text(json.dumps(predicate(),sort_keys=True)+'\n')
    elif args.command=='resolve':
        print(resolve(args.image))
    else:
        verify(args.image)


if __name__=='__main__':main()
