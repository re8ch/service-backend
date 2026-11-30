import json
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[1]
NAMES = {'source-controller', 'kustomize-controller', 'helm-controller', 'notification-controller',
         'image-reflector-controller', 'image-automation-controller', 're8ch-release-dispatcher'}
HISTORICAL_NAMES = NAMES | {'release-compat-controller'}

@pytest.mark.parametrize('path', ['clusters/re8ch', 'clusters/re8ch/flux-federation'])
def test_retired_workloads_cannot_return_from_any_render_entrypoint(kustomize_documents, path):
    docs = kustomize_documents(path)
    assert not [d for d in docs if d['kind'] == 'Deployment' and d['metadata']['name'] in NAMES]
    assert not [d for d in docs if d['kind'] == 'Service' and d['metadata']['name'] == 'helm-controller' and d['metadata'].get('namespace') == 'flux-system']
    assert docs


def test_deletion_plan_is_exact_and_preserves_unrelated_resources():
    plan = json.loads((ROOT / 'operations/releases/flux-retirement-inventory.json').read_text())
    rows = plan['deployments']
    assert len(rows) == 24
    assert len({r['uid'] for r in rows}) == 24
    assert len({(r['namespace'], r['name']) for r in rows}) == 24
    assert sum(r['requiresQuiesce'] for r in rows) == 2
    assert plan['propagationPolicy'] == 'Foreground'
    for r in rows:
        assert r['kind'] == 'Deployment' and r['apiVersion'] == 'apps/v1'
        assert r['name'] in HISTORICAL_NAMES and r['uid'] and r['resourceVersion']
        if not r['source'].startswith('clusters/re8ch/components/release-compat/'):
            assert (ROOT / r['source']).is_file()


def test_governance_declares_one_delivery_writer():
    required = ('bounded cloud SSA executor', 'sole cluster delivery writer')
    for path in ('README.md', 'AGENTS.md', 'catalogs/platform/modules/service-backend/MEMORY.md'):
        text = (ROOT / path).read_text()
        for phrase in required:
            assert phrase.lower() in text.lower(), f'{path} is missing {phrase!r}'

    forbidden = ('flux-bootstrap', 'root-flux-recovery')
    workflow_text = '\n'.join(path.read_text() for path in (ROOT / '.github/workflows').glob('*.yml'))
    for token in forbidden:
        assert token not in workflow_text
