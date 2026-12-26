import subprocess
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
MODULE = Path("catalogs/platform/modules/penrose")


def git(*args, cwd=ROOT):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def test_scheduling_delivery_matches_siren_source():
    pin = yaml.safe_load((ROOT / MODULE / "delivery.yaml").read_text())
    checkout = MODULE / "source"
    source = pin["sourcePath"]
    assert source == "platform/scheduling-fabric"
    assert git("ls-files", "--stage", str(checkout)).split()[:2] == ["160000", pin["sourceCommit"]]
    assert git("write-tree", "--prefix=" + source + "/") == pin["sourceTree"]
    assert not git("diff", "--name-only", "--", source)
    if (ROOT / checkout / ".git").exists():
        assert git("rev-parse", pin["sourceCommit"] + ":" + source, cwd=ROOT / checkout) == pin["sourceTree"]
