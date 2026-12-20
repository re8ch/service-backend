"""Compare a native GitHub ruleset GET response with the reviewed canary."""
import json
import sys
from pathlib import Path


def verify(actual):
    expected = json.loads(Path(__file__).with_name("navigation.json").read_text())
    if actual.get("source_type") != "Organization" or actual.get("source") != "re8ch":
        raise ValueError("unexpected ruleset owner")
    if not isinstance(actual.get("id"), int) or actual["id"] <= 0:
        raise ValueError("missing ruleset id")
    for field in ("name", "target", "enforcement", "conditions", "bypass_actors"):
        if actual.get(field) != expected[field]:
            raise ValueError(f"ruleset mismatch in {field}")
    rules = actual.get("rules", [])
    if len(rules) != len(expected["rules"]):
        raise ValueError("unexpected rule count")
    for rule in expected["rules"]:
        params = next((r["parameters"] for r in rules if r["type"] == rule["type"]), {})
        for key, value in rule["parameters"].items():
            if params.get(key) != value:
                raise ValueError(f"ruleset mismatch in {rule['type']}.{key}")
    return actual["id"]


if __name__ == "__main__":
    print(verify(json.load(sys.stdin)))
