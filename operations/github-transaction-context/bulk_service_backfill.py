"""Offline validation of the completed service PR migration. No API writes."""

import argparse
import json
from pathlib import Path

RECORD = Path(__file__).parent / "migrations/2026-11-26-service-backend-bulk-human.json"


def validate(data):
    rows = data["pullRequests"]
    repo = data["batch"]["repository"]
    if repo != "re8ch/service-backend" or data["metadata"]["parentIssue"] != f"{repo}#3128":
        raise ValueError("Unexpected repository or migration")
    if len(rows) != 48 or len({x["number"] for x in rows}) != 48:
        raise ValueError("Expected 48 distinct historical PRs")
    if data["batch"]["pullRequestCount"] != len(rows) or data["result"]["verified"] != len(rows) or data["result"]["failed"]:
        raise ValueError("Inconsistent migration totals")
    for row in rows:
        if (row["url"] != f"https://github.com/{repo}/pull/{row['number']}"
                or not row["primaryFactor"].startswith(repo + "#")
                or not row["primaryFactor"].split("#")[-1].isdigit()
                or row["stateBefore"] != "OPEN" or row["stateAfter"] != "OPEN"
                or row["nativeClosingReferenceReadback"] is not True or row["result"] != "complete"):
            raise ValueError(f"Invalid recorded transaction {row['number']}")
    return len(rows)


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    print(validate(json.loads(RECORD.read_text(encoding="utf-8"))))
