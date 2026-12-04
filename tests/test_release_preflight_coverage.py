import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_executor_cli_installs_preflight_without_an_opt_in_branch():
    tree = ast.parse((ROOT / 'operations/releases/ssa_executor.py').read_text())
    main = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
    guarded = next(n for n in main.body if isinstance(n, ast.Try))
    assignments = [n for n in guarded.body if isinstance(n, ast.Assign)]
    installed = [n for n in assignments if any(isinstance(t, ast.Attribute) and t.attr == 'dependency_gate' for t in n.targets)]
    assert len(installed) == 1
    assert isinstance(installed[0].value, ast.Call) and installed[0].value.func.id == 'gate'


def test_all_current_cli_release_workflows_share_the_default_guard():
    callers = {p.name for p in (ROOT / '.github/workflows').glob('*.yml')
               if 'python operations/releases/ssa_executor.py' in p.read_text()}
    assert {'main-domain-release.yml', 'main-domain-reconcile.yml', 'unified-release.yml',
            'auth-gateway-runtime-release.yml', 'tenant-platform-bootstrap.yml'} <= callers
    source = (ROOT / 'operations/releases/ssa_executor.py').read_text()
    assert 'if args.permission_preflight:' not in source
