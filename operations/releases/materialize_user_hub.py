"""Verify the exact Git-reviewed User Hub image and fixed two-object runtime."""
import argparse
from pathlib import Path
import yaml
from user_hub_image import verify

ROOT=Path(__file__).resolve().parents[2]
SOURCE=ROOT/'operations/releases/user-hub/runtime/resources.yaml'


def render():
    docs=list(yaml.safe_load_all(SOURCE.read_text()))
    expected={('Deployment','auth','re8ch-user-center')}
    if len(docs)!=1 or {(d['kind'],d['metadata'].get('namespace'),d['metadata']['name']) for d in docs}!=expected:
        raise ValueError('User Hub runtime inventory differs')
    deployment=next(d for d in docs if d['kind']=='Deployment')
    containers=deployment['spec']['template']['spec']['containers']
    if [c['name'] for c in containers]!=['web']:
        raise ValueError('User Hub runtime container differs')
    verify(containers[0]['image'])
    return docs


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',required=True,type=Path)
    args=parser.parse_args()
    args.output.write_text(yaml.safe_dump_all(render(),sort_keys=False))
