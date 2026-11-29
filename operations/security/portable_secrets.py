"""Reject changed portable Secrets that are plaintext or use another recipient."""

from __future__ import annotations

import argparse
from pathlib import Path
import subprocess
import sys

import yaml


ROOT = Path(__file__).resolve().parents[2]
SOPS_CONFIG = ROOT / ".sops.yaml"
ENCRYPTED_REGEX = "^(data|stringData)$"


class Rejected(ValueError):
    pass


def approved_recipient(config: Path = SOPS_CONFIG) -> str:
    document = yaml.safe_load(config.read_text())
    rules = document.get("creation_rules") if isinstance(document, dict) else None
    recipients = {
        rule.get("age")
        for rule in rules or []
        if isinstance(rule, dict) and rule.get("path_regex") == r"^.*\.sops\.ya?ml$"
    }
    if len(recipients) != 1 or None in recipients:
        raise Rejected(".sops.yaml must publish one repository-owned recipient")
    return recipients.pop()


def validate_document(document: object, recipient: str, path: Path) -> None:
    if not isinstance(document, dict):
        return
    if document.get("kind") != "Secret":
        return
    if path.name.endswith(".sops.yaml") or path.name.endswith(".sops.yml"):
        metadata = document.get("sops")
        if not isinstance(metadata, dict):
            raise Rejected(f"{path}: encrypted Secret lacks SOPS metadata")
        age = metadata.get("age")
        if not isinstance(age, list) or len(age) != 1 or not isinstance(age[0], dict):
            raise Rejected(f"{path}: encrypted Secret must have exactly one age recipient")
        if age[0].get("recipient") != recipient:
            raise Rejected(f"{path}: encrypted Secret does not use the repository recipient")
        if metadata.get("encrypted_regex") != ENCRYPTED_REGEX:
            raise Rejected(f"{path}: encrypted Secret must protect data|stringData")
        for field in ("data", "stringData"):
            values = document.get(field, {})
            if values is None:
                continue
            if not isinstance(values, dict) or any(
                not isinstance(value, str) or not value.startswith("ENC[")
                for value in values.values()
            ):
                raise Rejected(f"{path}: {field} contains a portable plaintext value")
        return
    raise Rejected(f"{path}: portable Secret must be a .sops.yaml document")


def validate_path(path: Path, recipient: str) -> None:
    if path.suffix not in {".yaml", ".yml"}:
        return
    try:
        documents = yaml.safe_load_all(path.read_text())
        for document in documents:
            validate_document(document, recipient, path)
    except yaml.YAMLError as error:
        raise Rejected(f"{path}: invalid YAML") from error


def changed_paths(base: str, head: str = "HEAD") -> list[Path]:
    merge_base = subprocess.check_output(
        ["git", "merge-base", base, head], cwd=ROOT, text=True
    ).strip()
    output = subprocess.check_output(
        ["git", "diff", "--diff-filter=ACMR", "--name-only", "-z", merge_base, head],
        cwd=ROOT,
    )
    return [ROOT / item.decode() for item in output.split(b"\0") if item]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    parser.add_argument("--head", default="HEAD")
    args = parser.parse_args(argv)
    try:
        recipient = approved_recipient()
        for path in changed_paths(args.base, args.head):
            validate_path(path, recipient)
    except (OSError, subprocess.CalledProcessError, Rejected) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
