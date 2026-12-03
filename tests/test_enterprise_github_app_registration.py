from pathlib import Path
import hashlib

import yaml


ROOT = Path(__file__).parents[1]
REGISTRATION = (
    ROOT
    / "operations/migrations/github-first-control-plane/github-app-registrations"
    / "re8ch-enterprise-governance.yaml"
)
SUITE = REGISTRATION.with_name("re8ch-enterprise-app-suite.yaml")
MATRIX = REGISTRATION.with_name("enterprise-organization-installation-matrix.yaml")
BRANDING = REGISTRATION.with_name("re8ch-enterprise-app-branding.yaml")
AGENT_IDENTITIES = REGISTRATION.with_name("agent-git-identity.yaml")
DEVELOPER_AI = REGISTRATION.with_name("developer-ai-boundary.yaml")
COLLABORATION = REGISTRATION.with_name("re8ch-enterprise-collaboration.yaml")
IDENTITY_BOUNDARY = REGISTRATION.with_name("identity-read-only-boundary.yaml")
BILLING_BOUNDARY = REGISTRATION.with_name("billing-read-only-boundary.yaml")


def registration():
    return yaml.safe_load(REGISTRATION.read_text())


def test_enterprise_governance_app_has_future_ready_governance_surface():
    spec = registration()["spec"]
    assert spec["owner"] == {"type": "enterprise", "slug": "re8ch"}
    assert spec["installationPolicy"]["allRepositories"] is False
    assert spec["installationPolicy"]["repositories"] == "selected"

    assert {
        "enterpriseOrganizationInstallations",
        "enterpriseRulesets",
    } <= set(spec["permissions"]["enterprise"])
    assert {
        "administration",
        "customProperties",
        "organizationHooks",
        "organizationProjects",
        "variables",
    } <= set(spec["permissions"]["organization"])
    assert {
        "actions",
        "administration",
        "checks",
        "deployments",
        "environments",
        "issues",
        "pullRequests",
        "repositoryCustomProperties",
        "repositoryHooks",
        "variables",
    } <= set(spec["permissions"]["repository"])


def test_enterprise_governance_app_does_not_absorb_executor_or_secret_authority():
    spec = registration()["spec"]
    repository_permissions = spec["permissions"]["repository"]
    assert repository_permissions["contents"] == "read"
    assert repository_permissions["workflows"] == "read"
    assert repository_permissions["secrets"] == "read"
    assert "repository-content-write" in spec["capabilities"]["denied"]
    assert "workflow-file-write" in spec["capabilities"]["denied"]
    assert "secret-value-return" in spec["capabilities"]["denied"]
    assert "ruleset-bypass" in spec["capabilities"]["denied"]
    assert repository_permissions["administration"] == "read"
    assert "delete-operations" in spec["capabilities"]["denied"]


def test_governance_changes_are_reviewed_and_verified():
    contract = registration()["spec"]["changeContract"]
    assert contract["phases"] == ["plan", "apply", "status"]
    assert "reviewed-declaration" in contract["applyRequires"]
    assert "read-back-effective-state" in contract["verification"]
    assert "audit-receipt" in contract["verification"]


def test_enterprise_suite_uses_durable_responsibility_boundaries():
    spec = yaml.safe_load(SUITE.read_text())["spec"]
    apps = spec["apps"]
    assert len(apps) == 7
    assert {app["name"] for app in apps} == {
        "re8ch-enterprise-governance",
        "re8ch-enterprise-delivery",
        "re8ch-enterprise-security",
        "re8ch-enterprise-collaboration",
        "re8ch-enterprise-developer-ai",
        "re8ch-enterprise-identity",
        "re8ch-enterprise-billing",
    }
    responsibilities = {
        responsibility
        for app in apps
        for responsibility in app["responsibilities"]
    }
    assert {
        "enterprise-rulesets",
        "contents-and-workflows",
        "advanced-security-products",
        "issues-and-pull-requests",
        "agent-tasks-secrets-and-variables",
        "enterprise-scim",
        "enterprise-billing",
    } <= responsibilities
    assert "ruleset-bypass" in spec["exclusions"]
    assert "all-delete-operations" in spec["exclusions"]
    assert spec["coverageContract"]["operationUnion"] == "all-supported-non-delete-github-api-operations"


def test_collaboration_app_owns_bounded_transaction_context_intake():
    spec = yaml.safe_load(COLLABORATION.read_text())["spec"]
    assert spec["owner"] == {"type": "enterprise", "slug": "re8ch"}
    assert spec["liveInstallation"]["installationId"] == 188595778
    assert spec["permissions"]["organization"] == {
        "organizationProjects": "write"
    }
    assert spec["permissionReadback"]["organizationProjects"] == "write"
    assert spec["permissionReadback"]["events"] == []
    intake = spec["capabilities"]["transactionContextIntake"]
    assert intake["repositories"] == ["re8ch/service-backend"]
    assert intake["tokenPermissions"] == {
        "issues": "write",
        "organizationProjects": "write",
    }
    assert "repository-content-write" in intake["denied"]
    assert "organization-administration" in intake["denied"]
    assert spec["webhook"]["active"] is False


def test_service_backend_intake_uses_collaboration_not_governance_or_maintenance():
    path = ROOT / ".github/workflows/transaction-context-intake.yml"
    raw = path.read_text()
    workflow = yaml.safe_load(raw)
    token = next(
        step
        for step in workflow["jobs"]["reconcile"]["steps"]
        if step.get("id") == "app"
    )
    assert "RE8CH_ENTERPRISE_COLLABORATION_APP_ID" in raw
    assert "RE8CH_ENTERPRISE_COLLABORATION_APP_PRIVATE_KEY" in raw
    assert "GITOPS_ENTERPRISE_MAINTENANCE" not in raw
    assert "RE8CH_ENTERPRISE_GOVERNANCE" not in raw
    assert token["with"]["permission-issues"] == "write"
    assert token["with"]["permission-organization-projects"] == "write"
    assert "permission-contents" not in token["with"]

    scheduled = (
        ROOT / ".github/workflows/gitops-transaction-context-intake.yml"
    ).read_text()
    assert "GITOPS_ENTERPRISE_MAINTENANCE_APP_ID" in scheduled


def test_installation_matrix_covers_every_observed_enterprise_organization():
    spec = yaml.safe_load(MATRIX.read_text())["spec"]
    assert len(spec["organizations"]) == 25
    assert len(spec["apps"]) == 7
    assert spec["rollout"]["privateKeys"] == "governance-and-delivery-keys-in-github-secrets"
    assert spec["rollout"]["effectivePermissionReadback"] == "complete"
    assert spec["governanceInstallation"]["installationId"] == 180243962
    assert spec["governanceInstallation"]["tokenProbe"]["result"] == "http-201"
    assert spec["deliveryInstallation"]["installationId"] == 188596145
    assert spec["deliveryInstallation"]["tokenProbe"]["result"] == "http-201"
    assert set(spec["permissionReadback"]["configuredPermissionCounts"]) == set(
        spec["apps"]
    )
    connector = spec["githubConnector"]
    assert connector["verifiedOrganizationInstallation"]["organization"] == "re8ch"
    assert connector["verifiedOrganizationInstallation"]["installationId"] == 167331919
    assert "does not inherit" in connector["boundary"]


def test_enterprise_app_branding_is_distinct_and_content_addressed():
    spec = yaml.safe_load(BRANDING.read_text())["spec"]
    apps = spec["apps"]
    assert spec["owner"] == {"type": "enterprise", "slug": "re8ch"}
    assert spec["shared"]["webhook"]["active"] is False
    assert len(apps) == 7
    assert len({app["badgeColor"] for app in apps}) == len(apps)
    for app in apps:
        avatar = BRANDING.parent / app["avatar"]
        assert avatar.is_file()
        assert hashlib.sha256(avatar.read_bytes()).hexdigest() == app["avatarSha256"]


def test_agent_git_identity_separates_commit_and_transport_actors():
    spec = yaml.safe_load(AGENT_IDENTITIES.read_text())["spec"]
    model = spec["githubIdentityModel"]
    assert model["githubSeat"] == "none"
    assert model["machineUser"] == "prohibited"
    assert model["pushAndApiActor"] == "re8ch-enterprise-delivery[bot]"
    assert model["pushApp"]["owner"] == {"type": "enterprise", "slug": "re8ch"}
    assert model["pushApp"]["installation"]["installationId"] == 188596145
    assert model["emailAssociation"]["githubUserAssociation"] == "none"
    assert model["botPresentation"]["perCommitSlug"] == "impossible"


def test_every_centurion_has_a_non_human_git_and_mailbox_mapping():
    spec = yaml.safe_load(AGENT_IDENTITIES.read_text())["spec"]
    agents = spec["agents"]
    assert len(agents) == 10
    assert len({agent["agentRef"] for agent in agents}) == len(agents)
    assert len({agent["gitName"] for agent in agents}) == len(agents)
    assert all(agent["gitName"] != "Woomou" for agent in agents)
    assert all(agent["mailboxRef"].startswith("tsi://re8ch-default/") for agent in agents)
    assert spec["commitIdentity"]["literalMailboxAddressInGitContract"] is False
    required = set(spec["commitIdentity"]["signing"]["identityEnvelope"]["requiredClaims"])
    assert {"agentRef", "gitEmailDigest", "commitSha", "appSlug", "installationId"} <= required


def test_developer_ai_is_a_selected_control_plane_not_a_delivery_actor():
    spec = yaml.safe_load(DEVELOPER_AI.read_text())["spec"]
    assert spec["desiredInstallation"] == {
        "organization": "re8ch",
        "repositorySelection": "selected",
        "repositories": ["re8ch/service-backend"],
        "rationale": (
            "Agent Town, ARC and BYOK declarations live in the control-plane repository"
        ),
    }
    assert spec["permissions"] == {
        "metadata": "read",
        "agentTasks": "write",
        "agentVariables": "write",
        "copilotAgentSettings": "write",
    }
    denied = set(spec["denied"])
    assert {"contents-write", "workflows-write", "agent-secrets-write"} <= denied
    assert spec["deliveryBoundary"]["gitAndPullRequestActor"] == (
        "re8ch-enterprise-delivery"
    )
    assert spec["interaction"]["webhook"]["active"] is False


def test_identity_app_is_enterprise_read_only_and_not_a_collaboration_actor():
    spec = yaml.safe_load(IDENTITY_BOUNDARY.read_text())["spec"]
    assert spec["desiredInstallation"]["targetType"] == "Enterprise"
    assert spec["permissions"] == {
        "enterprisePeople": "read",
        "enterpriseScim": "read",
        "enterpriseSso": "read",
        "enterpriseVerifiableDomains": "read",
    }
    assert spec["execution"]["mutation"] == "prohibited"
    assert spec["interaction"]["webhook"]["active"] is False
    assert spec["interaction"]["routineIssueOrPullRequestActor"] is False
    assert spec["evidence"]["organizationPlaceholder"]["effectivePermissions"] == {}
    assert "enterprise-scim-write" in spec["denied"]


def test_billing_app_reports_seats_and_usage_without_mutation():
    spec = yaml.safe_load(BILLING_BOUNDARY.read_text())["spec"]
    assert spec["desiredInstallation"]["targetType"] == "Enterprise"
    assert spec["permissions"] == {
        "enterpriseBilling": "read",
        "enterpriseCopilotMetrics": "read",
        "enterpriseCopilotUsage": "read",
    }
    assert spec["execution"]["mutation"] == "prohibited"
    assert spec["execution"]["publication"] == "aggregate-only"
    assert spec["interaction"]["webhook"]["active"] is False
    assert spec["interaction"]["routineIssueOrPullRequestActor"] is False
    assert "enterprise-license-policy-write" in spec["denied"]
    assert "no-new-enterprise-seat-proof" in spec["evidenceProducts"]
