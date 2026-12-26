import runpy
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
navigation = runpy.run_path(str(ROOT / "operations/workspace-controller/check_navigation.py"))


def test_only_exact_reviewed_links_can_be_auto_loaded():
    entries = [("100644", "changed", name) for name in (
        "AGENTS.md", "nested/agents.MD", "CLAUDE.md", "AGENTS.override.md",
        ".github/copilot-instructions.md", "a/.cursor/rules/new.mdc",
        "dir/MEMORY.md", "Gemini.md", ".claude/rules/x.md",
    )]
    entries.append(("120000", "link", "AGENTS.md"))
    assert list(navigation["violations"](entries + [("100644", "ok", "README.md")])) == [
        path for _, _, path in entries
    ]
