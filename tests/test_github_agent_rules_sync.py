"""Agent rules sync edits only its marked block and stays idempotent."""

import importlib.util
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / "operations/github-agent-rules/sync.py"
SPEC = importlib.util.spec_from_file_location("github_agent_rules_sync", PATH)
sync = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sync)

RULES = sync.RULES.read_text(encoding="utf-8")


def f(text):
    return {"type": "file", "text": text, "sha": "x"}


def test_missing_files_get_agents_block_and_claude_import():
    changes = sync.desired({"AGENTS.md": None, "CLAUDE.md": None}, RULES)
    assert sync.BEGIN in changes["AGENTS.md"] and RULES.strip() in changes["AGENTS.md"]
    assert changes["CLAUDE.md"] == "@AGENTS.md\n"


def test_existing_agents_keeps_its_content_and_is_idempotent():
    original = "# Repo rules\n\n- keep this\n"
    first = sync.desired({"AGENTS.md": f(original), "CLAUDE.md": f("@AGENTS.md\n")}, RULES)
    assert list(first) == ["AGENTS.md"]
    assert first["AGENTS.md"].startswith(original.rstrip("\n"))
    assert sync.desired({"AGENTS.md": f(first["AGENTS.md"]), "CLAUDE.md": f("@AGENTS.md\n")}, RULES) == {}


def test_stale_block_is_replaced_not_duplicated():
    stale = "# R\n\n" + sync.wrapped("old rule") + "\n## Tail\n"
    new = sync.upsert(stale, RULES)
    assert new.count(sync.END) == 1 and "old rule" not in new and "## Tail" in new


def test_claude_without_import_gets_block_and_symlinks_are_left_alone():
    changes = sync.desired({"AGENTS.md": {"type": "other", "text": "", "sha": None},
                            "CLAUDE.md": f("# Claude\n")}, RULES)
    assert list(changes) == ["CLAUDE.md"] and sync.BEGIN in changes["CLAUDE.md"]


def test_service_backend_agents_carries_current_block():
    text = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_text(encoding="utf-8")
    assert sync.upsert(text, RULES) == text


def test_empty_repository_is_skipped_not_an_error():
    class EmptyAPI:
        def pages(self, path, key=None):
            return [{"full_name": "re8ch/empty", "owner": {"login": "re8ch"}, "archived": False,
                     "fork": False, "size": 0, "pushed_at": "2026-12-01T00:00:00Z", "default_branch": "main"}]

    original = sync.sync_repo

    def boom(api, repo, rules, apply):
        raise sync.rollout.HTTPError(409, '{"message":"Git Repository is empty."}')

    sync.sync_repo = boom
    try:
        sync.rollout.Client = lambda token, scheme: EmptyAPI()
        results = sync.run({"re8ch": "t"}, ["re8ch"], RULES, True, 0)
    finally:
        sync.sync_repo = original
    assert results == [{"repo": "re8ch/empty", "action": "empty"}]
