"""Check tracked filenames, including symlinks, without reading their targets."""
from pathlib import PurePosixPath
import subprocess


def restricted(path):
    name = PurePosixPath(path.casefold())
    return name.name in {
        "agents.md", "agents.override.md", "claude.md", "claude.local.md",
        "memory.md", "gemini.md", "copilot-instructions.md", ".cursorrules",
        ".windsurfrules",
    } or any(folder in "/" + str(name) for folder in (
        "/.cursor/rules/", "/.claude/rules/", "/.github/instructions/", "/.windsurf/rules/",
    ))


def violations(entries):
    for mode, oid, path in entries:
        if not restricted(path):
            continue
        if path == "AGENTS.md" and mode == "100644" and oid == "92ca267ef492013a9ca8e59d68c1d4c479db05dd":
            continue
        yield path


if __name__ == "__main__":
    def tracked():
        for record in subprocess.check_output(["git", "ls-files", "-sz"]).split(b"\0"):
            if record:
                meta, path = record.split(b"\t", 1)
                mode, oid, _ = meta.decode().split()
                yield mode, oid, path.decode(errors="surrogateescape")

    failures = list(violations(tracked()))
    if failures:
        raise SystemExit(f"Only the reviewed root project links are allowed. Check {failures!r}")
