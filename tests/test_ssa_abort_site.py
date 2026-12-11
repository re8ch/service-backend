"""Abort diagnostics expose code positions only, never error text."""
import importlib.util
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'operations/releases'))
SPEC = importlib.util.spec_from_file_location('abort_site_executor', ROOT / 'operations/releases/ssa_executor.py')
module = importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(module)


def test_abort_site_names_function_and_hides_message():
    item = module.Executor.__new__(module.Executor)
    try:
        item.delete_bound({'apiVersion': 'v1', 'kind': 'ConfigMap', 'name': 'secret-token-value'})
    except module.Rejected as error:
        site = module.abort_site(error)
    assert site['type'] == 'Rejected' and site['category'] == 'rejected'
    assert site['frames'] and site['frames'][-1].startswith('delete_bound:')
    assert 'secret-token-value' not in str(site)
