import os
import subprocess
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
ACCEPTANCE = ROOT / "operations/gitops-acceptance"


def test_reference_executable_satisfies_black_box_user_journey():
    result = subprocess.run(
        [str(ACCEPTANCE / "run.sh")],
        text=True,
        capture_output=True,
        timeout=30,
        env={**os.environ, "GITOPS_BIN": str(ACCEPTANCE / "reference/gitops.py")},
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == "gitops acceptance: plan/apply/status/rollback contract passed"


def test_missing_selected_cli_fails_instead_of_skipping():
    result = subprocess.run(
        [str(ACCEPTANCE / "run.sh")],
        text=True,
        capture_output=True,
        timeout=30,
        env={**os.environ, "GITOPS_BIN": str(ACCEPTANCE / "missing-gitops")},
    )
    assert result.returncode != 0
    assert "is not an executable file" in result.stderr
