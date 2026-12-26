import datetime as dt
import importlib.util
import copy
from pathlib import Path
import pytest


SCRIPT = Path(__file__).parents[1] / "operations/github-transaction-context/intake.py"
SPEC = importlib.util.spec_from_file_location("transaction_context_intake", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_issue_form_work_type_maps_to_project_and_native_type():
    body = "### Work type\n\nGovernance\n\n### Outcome\n\nAutomate it"
    assert MODULE.work_type(body) == "Governance"
    assert MODULE.native_issue_type("Governance") == "Task"
    assert MODULE.native_issue_type("Bug") == "Bug"


def test_unknown_work_type_uses_safe_task_default():
    assert MODULE.work_type("### Work type\n\nUnknown") == "Task"


def test_defaults_are_deterministic_and_reviewable():
    values = MODULE.desired_fields("### Work type\n\nFeature", dt.date(2026, 11, 26))
    assert values == {
        "Status": "Todo",
        "Lifecycle": "Ready",
        "Context Status": "Ready",
        "Work Type": "Feature",
        "Start Date": "2026-11-26",
        "Target Date": "2026-12-10",
    }


def test_next_action_has_one_branch_and_closing_reference():
    comment = MODULE.next_action({"number": 3105, "title": "Automate Issue defaults"})
    assert "codex/3105-automate-issue-defaults" in comment
    assert "Closes #3105" in comment
    assert MODULE.MARKER in comment


def test_branch_slug_is_bounded():
    branch = MODULE.branch_name(1, "A" * 100)
    assert branch.startswith("codex/1-")
    assert len(branch.split("/", 1)[1].split("-", 1)[1]) == 48


def graph_data(item=True, marker=True):
    options = {
        "Status": ["Todo"],
        "Lifecycle": ["Ready"],
        "Context Status": ["Ready"],
        "Work Type": ["Task", "Bug"],
    }
    fields = []
    for name, values in options.items():
        fields.append({"id": f"field-{name}", "name": name, "options": [{"id": f"option-{value}", "name": value} for value in values]})
    fields.extend([
        {"id": "field-start", "name": "Start Date", "dataType": "DATE"},
        {"id": "field-target", "name": "Target Date", "dataType": "DATE"},
    ])
    return {
        "repository": {
            "issue": {
                "id": "issue", "number": 3105, "title": "Work", "body": "",
                "issueType": {"name": "Task"},
                "comments": {"nodes": [{"body": MODULE.MARKER}] if marker else []},
                "projectItems": {"nodes": [{
                    "id": "item",
                    "project": {"id": "project", "number": 2, "owner": {"login": "re8ch"}},
                    "fieldValues": {"nodes": []},
                }] if item else []},
            },
            "issueTypes": {"nodes": [{"id": "type-task", "name": "Task"}]},
        },
        "organization": {"projectV2": {"id": "project", "fields": {"nodes": fields}}},
    }


def test_reconcile_reuses_existing_item_and_comment(monkeypatch):
    calls = []
    monkeypatch.setattr(MODULE, "request", lambda *_args, **_kwargs: graph_data())
    monkeypatch.setattr(MODULE, "mutation", lambda _token, query, **variables: calls.append((query, variables)) or {})
    MODULE.reconcile("token", "re8ch/service-backend", 3105, dt.date(2026, 11, 26))
    assert not any("addProjectV2ItemById" in query for query, _ in calls)
    assert not any("addComment" in query for query, _ in calls)
    assert sum("updateProjectV2ItemFieldValue" in query for query, _ in calls) == 6


def test_reconcile_creates_missing_item_and_comment(monkeypatch):
    calls = []
    monkeypatch.setattr(MODULE, "request", lambda *_args, **_kwargs: graph_data(item=False, marker=False))

    def mutate(_token, query, **variables):
        calls.append((query, variables))
        if "addProjectV2ItemById" in query:
            return {"addProjectV2ItemById": {"item": {"id": "new-item"}}}
        return {}

    monkeypatch.setattr(MODULE, "mutation", mutate)
    MODULE.reconcile("token", "re8ch/service-backend", 3105, dt.date(2026, 11, 26))
    assert any("addProjectV2ItemById" in query for query, _ in calls)
    assert any("addComment" in query for query, _ in calls)


def test_reconcile_preserves_existing_project_values(monkeypatch):
    data = graph_data()
    data["repository"]["issue"]["projectItems"]["nodes"][0]["fieldValues"]["nodes"] = [
        {"name": "In Progress", "field": {"name": "Lifecycle"}},
        {"date": "2027-01-20", "field": {"name": "Target Date"}},
    ]
    calls = []
    monkeypatch.setattr(MODULE, "request", lambda *_args, **_kwargs: data)
    monkeypatch.setattr(MODULE, "mutation", lambda _token, query, **variables: calls.append((query, variables)) or {})
    MODULE.reconcile("token", "re8ch/service-backend", 3105, dt.date(2026, 11, 26))
    updated_fields = {
        variables.get("field")
        for query, variables in calls
        if "updateProjectV2ItemFieldValue" in query
    }
    assert "field-Lifecycle" not in updated_fields
    assert "field-target" not in updated_fields


def test_scan_reconciles_only_unmarked_open_issues(monkeypatch):
    scan_data = {
        "repository": {"issues": {"nodes": [
            {"number": 1, "comments": {"nodes": []}},
            {"number": 2, "comments": {"nodes": [{"body": MODULE.MARKER}]}},
        ]}}
    }
    reconciled = []
    monkeypatch.setattr(MODULE, "request", lambda *_args, **_kwargs: scan_data)
    monkeypatch.setattr(MODULE, "reconcile", lambda _token, _repo, number, *_args: reconciled.append(number))
    result = MODULE.scan("token", "re8ch/service-backend", dt.date(2026, 11, 26), "re8ch", 2)
    assert result == [1]
    assert reconciled == [1]


def test_scan_limits_titles_and_forwards_optional_fields(monkeypatch):
    nodes = [
        {"number": 1, "title": "[launch] CompoCV", "comments": {"nodes": []}},
        {"number": 2, "title": "[portfolio] Weekly review", "comments": {"nodes": []}},
        {"number": 3, "title": "[launch] Done", "comments": {"nodes": [{"body": MODULE.MARKER}]}},
    ]
    calls = []
    monkeypatch.setattr(MODULE, "request", lambda *_a, **_k: {"repository": {"issues": {"nodes": nodes}}})
    monkeypatch.setattr(MODULE, "reconcile", lambda _t, _r, number, *_a, **kwargs: calls.append((number, kwargs)))
    result = MODULE.scan("token", "re8ch/product-portfolio", dt.date(2026, 12, 25), "re8ch", 13,
                         title_prefix="[launch]", optional_project_fields=True)
    assert result == [1]
    assert calls == [(1, {"optional_project_fields": True, "verify": True})]


class NativeOwner:
    def __init__(self):
        self.data = graph_data(item=False, marker=False)
        self.data["organization"]["projectV2"].update(number=2, title="Approved Project", url="https://github.com/orgs/re8ch/projects/2")
        self.data["repository"]["issue"]["labels"] = {"nodes": [{"name": "project:other"}]}
        self.calls, self.reads, self.drift = [], 0, False

    def request(self, *_args, **_kwargs):
        self.reads += 1
        value = copy.deepcopy(self.data)
        if self.drift and self.reads > 1:
            value["repository"]["issue"]["projectItems"]["nodes"] = []
        return value

    def mutation(self, _token, query, **variables):
        self.calls.append(query)
        issue = self.data["repository"]["issue"]
        if "addProjectV2ItemById" in query:
            item = {"id": "item", "project": {"id": "project", "number": 2, "owner": {"login": "re8ch"}},
                    "fieldValues": {"nodes": []}}
            issue["projectItems"]["nodes"].append(item)
            return {"addProjectV2ItemById": {"item": {"id": "item"}}}
        if "updateProjectV2ItemFieldValue" in query:
            field = next(f for f in self.data["organization"]["projectV2"]["fields"]["nodes"] if f["id"] == variables["field"])
            value = variables["value"]
            node = {"field": {"name": field["name"]}}
            if "date" in value:
                node["date"] = value["date"]
            else:
                node["name"] = next(o["name"] for o in field["options"] if o["id"] == value["singleSelectOptionId"])
            issue["projectItems"]["nodes"][0]["fieldValues"]["nodes"].append(node)
        return {}

    def install(self, monkeypatch):
        monkeypatch.setattr(MODULE, "request", self.request)
        monkeypatch.setattr(MODULE, "mutation", self.mutation)


def test_verified_context_requires_native_membership_type_and_fields(monkeypatch):
    owner = NativeOwner()
    owner.install(monkeypatch)
    report = MODULE.reconcile("fixture", "re8ch/service-backend", 3105, dt.date(2026, 12, 11), verify=True)
    assert report["verified"] is True and report["project"]["id"] == "project"
    assert len(report["verifiedFields"]) == 6 and owner.reads == 2


def test_failed_membership_readback_does_not_publish_completion_marker(monkeypatch):
    owner = NativeOwner()
    owner.drift = True
    owner.install(monkeypatch)
    with pytest.raises(RuntimeError, match="read-back"):
        MODULE.reconcile("fixture", "re8ch/service-backend", 3105, dt.date(2026, 12, 11), verify=True)
    assert not any("addComment" in query for query in owner.calls)


def test_declared_optional_bindings_do_not_create_fields_or_overwrite_native_type(monkeypatch):
    owner = NativeOwner()
    owner.data["organization"]["projectV2"]["fields"]["nodes"] = [{"id": "custom", "name": "Custom Status", "options": []}]
    owner.data["repository"]["issue"]["issueType"] = {"name": "Bug"}
    owner.install(monkeypatch)
    report = MODULE.reconcile("fixture", "re8ch/service-backend", 3105, dt.date(2026, 12, 11),
                              verify=True, optional_project_fields=True, preserve_existing_type=True)
    assert report["issueType"] == "Bug" and report["verifiedFields"] == []
    assert not any("updateIssue" in query or "updateProjectV2ItemFieldValue" in query for query in owner.calls)


def test_strict_missing_binding_is_rejected_before_any_native_write(monkeypatch):
    owner = NativeOwner()
    owner.data["organization"]["projectV2"]["fields"]["nodes"] = []
    owner.install(monkeypatch)
    with pytest.raises(RuntimeError, match="required binding"):
        MODULE.reconcile("fixture", "re8ch/service-backend", 3105, dt.date(2026, 12, 11), verify=True)
    assert owner.calls == []


def test_declared_project_id_is_verified_before_any_native_write(monkeypatch):
    owner = NativeOwner()
    owner.install(monkeypatch)
    with pytest.raises(RuntimeError, match="repository declaration"):
        MODULE.reconcile("fixture", "re8ch/service-backend", 3105, dt.date(2026, 12, 11),
                         verify=True, expected_project_id="different-project")
    assert owner.calls == []


def test_conflicting_approved_membership_is_preserved_without_adding_another(monkeypatch):
    owner = NativeOwner()
    owner.data["repository"]["issue"]["projectItems"]["nodes"] = [{
        "id": "other-item", "project": {"id": "other-project", "number": 3, "owner": {"login": "re8ch"}}}]
    owner.install(monkeypatch)
    with pytest.raises(RuntimeError, match="conflicting approved"):
        MODULE.reconcile("fixture", "re8ch/service-backend", 3105, dt.date(2026, 12, 11),
                         verify=True, allowed_project_ids={"project", "other-project"})
    assert owner.calls == []


def test_requirement_label_parity_is_verified_before_native_writes(monkeypatch):
    owner = NativeOwner()
    owner.data["repository"]["issue"]["labels"]["nodes"] = [{"name": "project:governance"}]
    owner.install(monkeypatch)
    with pytest.raises(RuntimeError, match="requirement label"):
        MODULE.reconcile("fixture", "re8ch/service-backend", 3105, dt.date(2026, 12, 11), verify=True,
                         expected_project_label="project:other", allowed_project_labels={"project:other", "project:governance"})
    assert owner.calls == []
