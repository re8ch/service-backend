from pathlib import Path
import json
import os
import subprocess
import sys
import pytest
import yaml

ROOT=Path(__file__).parents[1]


def test_runner_pull_uses_exact_managed_secret():
    docs=list(yaml.safe_load_all((ROOT/"operations/api-conformance/runtime.yaml").read_text()))
    # Kyverno requires namespace-wide Secret reads for generate admission.
    # Do not enable cloning in the namespace containing the App private key.
    assert not any(x["kind"]=="ClusterPolicy" for x in docs)
    source=next(x for x in docs if x["kind"]=="Role" and x["metadata"]["name"]=="api-conformance-pull-source")
    assert source["rules"][0]["verbs"]==["get"]
    assert source["rules"][0]["resourceNames"]==["harbor-functions-shared-pull"]
    target=next(x for x in docs if x["kind"]=="Role" and x["metadata"]["name"]=="api-conformance-pull-target")
    assert target["rules"][1]["resourceNames"]==["harbor-functions-shared-pull"]
    assert "list" not in target["rules"][1]["verbs"]


def test_release_requires_version_scan_and_signature():
    text=(ROOT/".github/workflows/conformance-runner-release.yml").read_text()
    for required in ["merge-base --is-ancestor", "4.29.1", "HIGH,CRITICAL --exit-code 1", "cosign verify", "ghcr.io/re8ch/service-backend-conformance-runner", "provenance: mode=max", "sbom: true"]:
        assert required in text
    assert "maxRegistryConcurrency = 1" in text
    assert "timeout-minutes: 30" in text


def test_primary_build_has_no_harbor_credential_or_runtime_delivery():
    text=(ROOT/".github/workflows/conformance-runner-release.yml").read_text()
    workflow=yaml.safe_load(text)
    assert workflow['permissions']=={'contents':'read','packages':'write','id-token':'write'}
    steps=workflow['jobs']['release']['steps']
    login=next(x for x in steps if x.get('uses','').startswith('docker/login-action@'))
    assert login['with']=={'registry':'ghcr.io','username':'${{ github.actor }}','password':'${{ secrets.GITHUB_TOKEN }}'}
    assert 'HARBOR' not in text and 'registry.re8ch.com' not in text
    names=[x.get('name','') for x in steps]
    assert names.index('Verify runner version and scan before signing') < names.index('Sign and verify immutable digest') < names.index('Record verified immutable build receipt')
    sign=next(x for x in steps if x.get('name')=='Sign and verify immutable digest')
    assert 'conformance-runner-release.yml@refs/heads/main' in sign['env']['IDENTITY']
    assert 'cosign verify --certificate-identity "$IDENTITY" --certificate-oidc-issuer https://token.actions.githubusercontent.com "$IMAGE"' in sign['run']
    assert all('continue-on-error' not in x and 'if' not in x for x in steps)


@pytest.mark.parametrize('fault',[None,'source','digest','repository'])
def test_real_receipt_script_binds_checkout_and_distinguishes_workflow_source(tmp_path,fault):
    workflow=yaml.safe_load((ROOT/".github/workflows/conformance-runner-release.yml").read_text())
    script=next(x['run'] for x in workflow['jobs']['release']['steps'] if x.get('name')=='Record verified immutable build receipt')
    source=subprocess.check_output(['git','rev-parse','HEAD'],cwd=ROOT,text=True).strip()
    gitdir=subprocess.check_output(['git','rev-parse','--absolute-git-dir'],cwd=ROOT,text=True).strip()
    env={**os.environ,'GIT_DIR':gitdir,'SOURCE_REVISION':source,'GITHUB_SHA':'f'*40,
         'IMAGE':'ghcr.io/re8ch/service-backend-conformance-runner@sha256:'+'a'*64,
         'GITHUB_REPOSITORY':'re8ch/service-backend','GITHUB_REF':'refs/heads/main',
         'GITHUB_RUN_ID':'123','GITHUB_RUN_ATTEMPT':'2'}
    if fault=='source':env['SOURCE_REVISION']='0'*40
    if fault=='digest':env['IMAGE']='ghcr.io/re8ch/service-backend-conformance-runner:latest'
    if fault=='repository':env['GITHUB_REPOSITORY']='other/repository'
    # Execute the actual YAML's receipt body against real checkout metadata.
    body=script.split("python - <<'PY'\n",1)[1].rsplit('\nPY',1)[0]
    result=subprocess.run([sys.executable,'-c',body],cwd=tmp_path,env=env,capture_output=True,text=True)
    receipt=tmp_path/'conformance-runner-build.json'
    if fault:
        assert result.returncode!=0 and not receipt.exists()
    else:
        assert result.returncode==0,result.stderr
        value=json.loads(receipt.read_text())
        assert value['sourceRevision']==source and value['buildWorkflowRevision']=='f'*40
        assert value['runtimeUpdated'] is False and value['harborPromoted'] is False
        assert value['buildRun'].endswith('/123/attempts/2')


def test_sealed_runner_removes_build_tools_and_smoke_tests_runtime():
    text=(ROOT/"operations/api-conformance/Dockerfile.runner").read_text()
    assert text.count("pip uninstall --yes setuptools wheel") == 2
    assert text.count("pip uninstall --yes pip") == 2
    assert "pip check" in text and "schemathesis --version" in text
    assert text.count('-m pip check') == 2
    assert "import runner, budget_hooks, requests, schemathesis" in text
    assert text.index("USER 65532:65532") < text.index("RUN RE8CH_REQUEST_BUDGET=/tmp/import-check python -c")
    sealed = text.split('USER 65532:65532', 1)[1]
    assert '/opt/python/bin/python3.14t -c' in sealed and '/opt/venv/bin/python -c' in sealed
    assert sealed.count('assert version("certifi") == "2026.10.18"') == 2
    assert sealed.count('assert version("msgpack") == "1.2.3"') == 2
