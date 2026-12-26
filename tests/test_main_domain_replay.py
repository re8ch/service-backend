from pathlib import Path
import sys
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
import main_domain_profile as profile


def test_replay_matrix_is_exact_and_excludes_external_authorities():
    entries = profile.replay_matrix()
    assert entries
    assert {entry['domain'] for entry in entries} == {'data-storage', 'operations-ui', 'tenant-runtime'}
    assert 'main-commerce-billing-payments' in profile.retired_releases()
    assert not any(entry['release-id'].startswith('main-commerce-billing-') for entry in entries)
    for entry in entries:
        contract = yaml.safe_load((ROOT / entry['contract']).read_text())
        assert entry['environment'] == 'release-reconciler-' + entry['domain']
        assert entry['audience'] == 'https://kube-api.re8ch.com/' + entry['environment']
        assert contract['spec']['provenance']['environment'] != entry['environment']
        assert entry['signer'] == contract['spec']['provenance']['signer']
        assert profile.validate_contract(Path(entry['contract']))['namespace'] == entry['namespace']


def test_reconcile_workflow_has_no_publish_or_caller_artifact_input():
    raw = (ROOT / '.github/workflows/main-domain-reconcile.yml').read_text()
    workflow = yaml.safe_load(raw)
    triggers = workflow.get('on', workflow.get(True))
    assert set(triggers['workflow_dispatch']['inputs']) == {'delivery_id'}
    assert set(triggers) == {'workflow_dispatch', 'schedule'}
    assert triggers['schedule'] == [{'cron': '17 1 * * *'}]
    job = workflow['jobs']['reconcile']
    assert job['permissions'] == {'contents': 'read', 'id-token': 'write', 'packages': 'read'}
    assert job['environment'] == '${{ matrix.environment }}'
    assert job['concurrency'] == {'group': 'main-domain-release-${{ matrix.contract }}', 'cancel-in-progress': False}
    assert 'flux push' not in raw and 'cosign sign' not in raw and 'kubectl kustomize' not in raw
    assert 'accepted-bundle --configmap' in raw and 'request --replay-only' in raw
    assert 'replay-decision --configmap' in raw
    assert 'accepted release is $decision' in raw
    assert 'No accepted artifact' in raw
    assert 'state-patch' in raw and 'cosign verify' in raw
    assert '--observe-only' in raw
    assert '--force-conflicts' not in raw
    assert "KUBE_API_CA: '${{ secrets.KUBE_API_CA_PEM }}'" in raw
    assert 'printf \'%s\' "$KUBE_API_CA" > "$RUNNER_TEMP/re8ch-ca.crt"' in raw
    assert '--certificate-authority="$RUNNER_TEMP/re8ch-ca.crt" --embed-certs=true' in raw
    assert '--insecure-skip-tls-verify' not in raw


def test_cloud_reconcilers_use_public_edge_https_port():
    paths = [
        ROOT / '.github/workflows/main-domain-reconcile.yml',
        ROOT / '.github/workflows/main-domain-release.yml',
        ROOT / '.github/workflows/node-contract-observer.yml',
        ROOT / '.github/workflows/unified-release.yml',
        ROOT / 'operations/releases/cloud-view/collect.py',
        ROOT / 'operations/releases/refresh_kubeconfig.py',
    ]
    for path in paths:
        raw = path.read_text()
        assert 'https://kube-api.service.re8ch.com' in raw
        assert 'https://kube-api.service.re8ch.com:' not in raw
        assert 'https://kube-api.re8ch.com:6443' not in raw

def test_durable_state_write_refreshes_expired_outer_identity(tmp_path):
    import os
    import subprocess
    for workflow, job in [('main-domain-release.yml', 'execute'), ('main-domain-reconcile.yml', 'reconcile')]:
        definition = yaml.safe_load((ROOT / '.github/workflows' / workflow).read_text())
        script = next(step['run'] for step in definition['jobs'][job]['steps'] if 'state-patch --configmap' in step.get('run', ''))
        # The complete delivery body now runs under the shared writer wrapper.
        # Exercise the exact token-refresh/write subsection, not its heredoc delimiter.
        if "<<'RE8CH_WRITER_BODY'" in script:
            script = script.split("<<'RE8CH_WRITER_BODY'\n", 1)[1].rsplit('\nRE8CH_WRITER_BODY', 1)[0]
        script = script[script.rindex('if [[ -s "$RUNNER_TEMP/state-patch.json"'):]
        assert '--token=' not in script and 'Authorization: bearer' not in script
        run_dir = tmp_path / job
        run_dir.mkdir()
        (run_dir / 'state-patch.json').write_text('{}')
        (run_dir / 'result.json').write_text('{"outcome":"healthy","health":{"status":"healthy"}}')
        bins = run_dir / 'bin'
        bins.mkdir()
        for name, body in {
            'python': '[ "$1" = operations/releases/refresh_kubeconfig.py ] && [ "$REFRESH_FAIL" = no ] || exit 22\ntouch "$RUNNER_TEMP/refreshed"',
            'kubectl': '[ "$1 $2" = "patch configmap" ] && [ -f "$RUNNER_TEMP/refreshed" ] || exit 32\ntouch "$RUNNER_TEMP/patched"',
        }.items():
            path = bins / name
            path.write_text('#!/bin/sh\n' + body + '\n')
            path.chmod(0o755)
        env = {**os.environ, 'PATH': str(bins) + os.pathsep + os.environ['PATH'], 'RUNNER_TEMP': str(run_dir),
               'REFRESH_FAIL': 'no', 'state_name': 'ssa-state-demo', 'TARGET_NAMESPACE': 'ops', 'executor_status': '0'}
        subprocess.run(['bash', '-euo', 'pipefail', '-c', script], env=env, check=True, capture_output=True)
        assert (run_dir / 'patched').exists()
        (run_dir / 'patched').unlink()
        (run_dir / 'refreshed').unlink()
        env['REFRESH_FAIL'] = 'yes'
        result = subprocess.run(['bash', '-euo', 'pipefail', '-c', script], env=env, capture_output=True)
        assert result.returncode != 0
        assert not (run_dir / 'patched').exists()


def test_refresh_uses_existing_oidc_guards_and_atomic_private_kubeconfig(tmp_path, monkeypatch, capsys):
    import refresh_kubeconfig as refresh
    import pytest
    path = tmp_path / 'kubeconfig'
    original = {'users': [{'name': 'release-executor', 'user': {'token': 'old'}},
                          {'name': 'other', 'user': {'token': 'unchanged'}}],
                'current-context': 'release-executor', 'clusters': [{'name': 'cluster'}]}
    path.write_text(yaml.safe_dump(original))
    monkeypatch.setenv('KUBECONFIG', str(path))
    monkeypatch.setattr(refresh.Executor, 'actions_kube_token', lambda self: 'fresh-fixture-token')
    refresh.refresh()
    updated = yaml.safe_load(path.read_text())
    assert updated['users'][0]['user'] == {'token': 'fresh-fixture-token'}
    assert updated['users'][1:] == original['users'][1:]
    assert updated['clusters'] == original['clusters']
    assert path.stat().st_mode & 0o777 == 0o600
    assert capsys.readouterr() == ('', '')
    before = path.read_bytes()
    monkeypatch.setattr(refresh.Executor, 'actions_kube_token', lambda self: None)
    with pytest.raises(refresh.Rejected):
        refresh.refresh()
    assert path.read_bytes() == before


def test_reviewed_takeover_is_publish_only_with_exact_objects(tmp_path):
    import os
    import subprocess
    workflow = yaml.safe_load((ROOT / '.github/workflows/main-domain-release.yml').read_text())
    script = next(step['run'] for step in workflow['jobs']['execute']['steps'] if 'takeover_args=(--action reconcile)' in step.get('run', ''))
    script = script[script.index('takeover_args=(--action reconcile)'):script.index('python operations/releases/operation_materialize.py request')]
    expected = {'main-commerce-billing-customer-catalog': 'apps/Deployment/payments/re8ch-catalog',
                'main-data-storage-ops': 'apps/Deployment/ops/cloudbeaver',
                'main-operations-ui-headlamp': 'apps/Deployment/headlamp/headlamp',
                'main-operations-ui-comfy-agent': 'apps/Deployment/comfy-agent/comfyui-amd',
                'main-tenant-runtime-ai-operations': 'apps/Deployment/ai-operations/re8ch-cloud-platform',
                'main-tenant-runtime-scheduler-system': 'core/ConfigMap/scheduler-system/scheduler-plugins-config',
                'main-tenant-runtime-scheduling-system': 'apps/Deployment/scheduling-system/penrose-controller',
                'main-tenant-runtime-tenant-infrastructure': 'apps/Deployment/tenant-infrastructure/tenant-provider-reconciler',
                'main-tenant-runtime-platform-bootstrap-admission':
                    'admissionregistration.k8s.io/ValidatingAdmissionPolicy/_/github-tenant-platform-bootstrap'}
    for path in (ROOT / 'contracts/releases/main-domain').glob('*.yaml'):
        contract = yaml.safe_load(path.read_text())
        allowed = contract['spec']['authorization'].get('forceConflictObjects', [])
        expected_objects = ([expected[path.stem]] if path.stem in expected else [])
        if path.stem == 'main-tenant-runtime-scheduling-system':
            expected_objects.append('core/ConfigMap/scheduling-system/penrose-controller-source-g84b7f4526')
        if path.stem == 'main-operations-ui-headlamp':
            expected_objects.append('core/ConfigMap/headlamp/headlamp-public-edge-v033-mb4t89f2c6')
            expected_objects.append('core/ConfigMap/headlamp/headlamp-birfucate-browser-v048-dhtf86f4bh')
        if path.stem == 'main-operations-ui-comfy-agent':
            expected_objects += [
                'apps/Deployment/comfy-agent/comfyui-agent-r640',
                'core/ConfigMap/comfy-agent/comfyui-agent',
                'core/Service/comfy-agent/comfyui-agent',
                'core/Service/comfy-agent/comfyui-amd',
                'gateway.networking.k8s.io/HTTPRoute/comfy-agent/agent-rendering',
            ]
        if path.stem == 'main-tenant-runtime-ai-operations':
            expected_objects += ['core/ConfigMap/ai-operations/cloud-cluster-bindings',
                                 'apps/Deployment/ai-operations/re8ch-ssh-broker']
        if path.stem == 'main-tenant-runtime-platform-bootstrap-admission':
            expected_objects.append(
                'admissionregistration.k8s.io/ValidatingAdmissionPolicyBinding/_/github-tenant-platform-bootstrap')
        assert allowed == expected_objects
    for release, mode, enabled, success in [
        ('main-commerce-billing-customer-catalog', 'publish', 'true', True),
        ('main-commerce-billing-customer-catalog', 'reconcile', 'true', False),
        ('main-data-storage-ops', 'publish', 'true', True),
        ('main-operations-ui-headlamp', 'publish', 'true', True),
        ('main-operations-ui-comfy-agent', 'publish', 'true', True),
        ('main-tenant-runtime-ai-operations', 'publish', 'true', True),
        ('main-tenant-runtime-scheduler-system', 'publish', 'true', True),
        ('main-tenant-runtime-scheduling-system', 'publish', 'true', True),
        ('main-tenant-runtime-tenant-infrastructure', 'publish', 'true', True),
        ('main-tenant-runtime-platform-bootstrap-admission', 'publish', 'true', True),
        ('main-tenant-runtime-platform-bootstrap-admission', 'reconcile', 'true', False),
        ('main-data-storage-ops', 'reconcile', 'true', False),
        ('main-data-storage-cluster-bootstrap', 'publish', 'true', False),
        ('main-data-storage-ops', 'publish', 'false', True),
    ]:
        env = {**os.environ, 'RELEASE_ID': release, 'RELEASE_MODE': mode, 'REVIEWED_TAKEOVER': enabled}
        result = subprocess.run(['bash', '-euo', 'pipefail', '-c', script + '\nprintf "%s\\n" "${takeover_args[@]}"'], env=env, text=True, capture_output=True)
        assert (result.returncode == 0) == success
        if success and enabled == 'true':
            expected_args = ['--action', 'force-reconcile', '--force-object', expected[release]]
            if release == 'main-tenant-runtime-scheduling-system':
                expected_args += ['--force-object', 'core/ConfigMap/scheduling-system/penrose-controller-source-g84b7f4526']
            if release == 'main-operations-ui-headlamp':
                expected_args += ['--force-object', 'core/ConfigMap/headlamp/headlamp-public-edge-v033-mb4t89f2c6']
                expected_args += ['--force-object', 'core/ConfigMap/headlamp/headlamp-birfucate-browser-v048-dhtf86f4bh']
            if release == 'main-operations-ui-comfy-agent':
                expected_args += [
                    '--force-object', 'apps/Deployment/comfy-agent/comfyui-agent-r640',
                    '--force-object', 'core/ConfigMap/comfy-agent/comfyui-agent',
                    '--force-object', 'core/Service/comfy-agent/comfyui-agent',
                    '--force-object', 'core/Service/comfy-agent/comfyui-amd',
                    '--force-object', 'gateway.networking.k8s.io/HTTPRoute/comfy-agent/agent-rendering',
                ]
            if release == 'main-tenant-runtime-ai-operations':
                expected_args += ['--force-object', 'core/ConfigMap/ai-operations/cloud-cluster-bindings',
                                  '--force-object', 'apps/Deployment/ai-operations/re8ch-ssh-broker']
            if release == 'main-tenant-runtime-platform-bootstrap-admission':
                expected_args += [
                    '--force-object',
                    'admissionregistration.k8s.io/ValidatingAdmissionPolicyBinding/_/github-tenant-platform-bootstrap',
                ]
            assert result.stdout.splitlines() == expected_args
        if success and enabled == 'false':
            assert result.stdout.splitlines() == ['--action', 'reconcile']


def test_retired_identity_contracts_cannot_publish_or_replay():
    import pytest
    retired = {"main-tenant-runtime-scheduler-system", "main-tenant-runtime-scheduling-system",
               "main-commerce-billing-payments", "main-data-storage-supabase-pg-re8ch",
               "main-data-storage-toolhive-system", "main-data-storage-cloud-disk", "main-operations-ui-supabase-pg-re8ch"}
    assert set(profile.retired_releases()) == retired
    assert retired.isdisjoint({entry["release-id"] for entry in profile.replay_matrix()})
    for name in retired:
        path = Path("contracts/releases/main-domain") / (name + ".yaml")
        contract = yaml.safe_load((ROOT / path).read_text())
        assert profile.replay_provenance(contract) is None
        with pytest.raises(ValueError, match="retired from main execution"):
            profile.validate_contract(path)


def test_toolhive_retirement_records_the_live_storage_authority():
    retirement = profile.retired_releases()["main-data-storage-toolhive-system"]
    assert retirement == {
        "destinationRepository": "strata-silica/storage-gitops",
        "reason": "storage authority migration completed; preserve the accepted external bundle and field manager",
        "acceptedSourceCommit": "ac868a5151cf29cd9e972f4c3a52d4d80d3d2ab9",
        "acceptedDigest": "sha256:ecb9862fa05c6dcfc6788c75256cc66128f3471eaa6ad9aa716d997f9929d971",
    }


def test_private_kubeconfig_initializer_refuses_overwrite_and_keeps_token_out_of_output(tmp_path, monkeypatch, capsys):
    import pytest
    import refresh_kubeconfig as refresh
    path = tmp_path / 'kubeconfig'
    monkeypatch.setenv('KUBECONFIG', str(path))
    monkeypatch.setattr(refresh.Executor, 'actions_kube_token', lambda self: 'PRIVATE-TOKEN')
    refresh.initialize()
    assert path.stat().st_mode & 0o777 == 0o600
    config = yaml.safe_load(path.read_text())
    assert config['clusters'][0]['cluster']['server'] == 'https://kube-api.service.re8ch.com'
    assert 'certificate-authority-data' not in config['clusters'][0]['cluster']
    assert config['users'][0]['user']['token'] == 'PRIVATE-TOKEN'
    assert 'PRIVATE-TOKEN' not in capsys.readouterr().out
    with pytest.raises(FileExistsError):
        refresh.initialize()


def test_main_profile_rejects_other_clusters_without_rejecting_remote_references(tmp_path, monkeypatch):
    import copy
    import pytest
    entry = profile.replay_matrix()[0]
    path = Path(entry['contract'])
    original = yaml.safe_load((ROOT / path).read_text())
    target = tmp_path / path
    target.parent.mkdir(parents=True)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(profile, 'CONTRACT_ROOT', tmp_path / 'contracts/releases/main-domain')
    for cluster in ('re8ch-atlantic', 'unknown', None):
        contract = copy.deepcopy(original)
        contract['spec']['target']['cluster'] = cluster
        target.write_text(yaml.safe_dump(contract))
        with pytest.raises(ValueError, match='independent cluster profile'):
            profile.validate_contract(path)
    original['metadata'].setdefault('annotations', {})['consumer.re8ch.com/remote-cluster'] = 're8ch-atlantic'
    target.write_text(yaml.safe_dump(original))
    assert profile.validate_contract(path)['release-id'] == entry['release-id']


def test_denial_probe_separates_discovery_warning_from_authorization(tmp_path):
    import os
    import subprocess
    workflow = yaml.safe_load((ROOT / '.github/workflows/main-domain-reconcile.yml').read_text())
    script = next(s['run'] for s in workflow['jobs']['reconcile']['steps']
                  if s.get('name') == 'Acquire exact OIDC identity and prove denials')
    function = script[script.index('can_i() {'):script.index('prove_patch() {')]
    bins = tmp_path / 'bin'
    bins.mkdir()
    kubectl = bins / 'kubectl'
    kubectl.write_text('''#!/bin/sh
case "$PROBE_CASE" in
  denied) echo "Warning: resource type is absent" >&2; echo no; exit 1 ;;
  allowed) echo yes; exit 0 ;;
  unavailable) echo "Error: connection unavailable" >&2; exit 1 ;;
  forbidden) echo "Error from server (Forbidden)" >&2; exit 1 ;;
esac
''')
    kubectl.chmod(0o755)
    sleep = bins / 'sleep'
    sleep.write_text('#!/bin/sh\nexit 0\n')
    sleep.chmod(0o755)
    for case, expected in [('denied', 'no'), ('allowed', 'yes'),
                           ('unavailable', None), ('forbidden', None)]:
        result = subprocess.run(['bash', '-euo', 'pipefail', '-c', function + '\ncan_i patch absent.example'],
                                env={**os.environ, 'PATH': str(bins) + os.pathsep + os.environ['PATH'],
                                     'RUNNER_TEMP': str(tmp_path), 'PROBE_CASE': case},
                                capture_output=True, text=True)
        if expected is None:
            assert result.returncode != 0
            assert result.stdout == ''
        else:
            assert result.returncode == 0
            assert result.stdout.strip() == expected


def test_customer_domain_replay_excludes_supplier_storage_internals():
    import supplier_product_guard
    entries = profile.replay_matrix()
    for entry in entries:
        supplier_product_guard.validate_value(yaml.safe_load((ROOT / entry['contract']).read_text()), only_owner='strata-silica/storage-gitops')
        assert entry['namespace'] not in {'cloud-disk','harbor','rook-ceph'}
        assert entry['release-id'] != 'main-data-storage-cluster-bootstrap'
    for name in ['main-data-storage-cloud-disk','main-data-storage-toolhive-system','main-data-storage-cluster-bootstrap']:
        contract = yaml.safe_load((ROOT/'contracts/releases/main-domain'/f'{name}.yaml').read_text())
        assert profile.replay_provenance(contract) is None
