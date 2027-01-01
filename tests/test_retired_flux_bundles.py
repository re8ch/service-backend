import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
without_flux = runpy.run_path(str(ROOT / "operations/releases/compile_domain_bundles.py"))["without_flux"]


def test_only_top_level_flux_documents_are_removed():
    retained = """apiVersion: v1
kind: ConfigMap
metadata: {name: policy, namespace: flux-system}
data:
  example: |
    ---
    apiVersion: source.toolkit.fluxcd.io/v1
"""
    bootstrap = """apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
"""
    source = """apiVersion: source.toolkit.fluxcd.io/v1
kind: OCIRepository
"""
    native = """apiVersion: kustomize.config.k8s.io/v1beta1
kind: Kustomization
"""
    assert without_flux("---\n".join([source, retained, bootstrap, native])) == retained + "---\n" + native
