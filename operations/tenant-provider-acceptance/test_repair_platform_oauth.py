import importlib.util
from pathlib import Path


PATH = Path(__file__).with_name("repair_platform_oauth.py")
SPEC = importlib.util.spec_from_file_location("repair_platform_oauth", PATH)
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


class FakeMCP:
    calls = []

    def __init__(self, url, token, tenant):
        self.url, self.token, self.tenant = url, token, tenant

    def call(self, method, params):
        self.calls.append((self.url, self.tenant, method, params))
        if method == "tools/list":
            names = ({"pg_re8ch_migration_preview", "pg_re8ch_migration_apply"}
                     if self.url == MODULE.DATABASE else {
                         "oauth_application_register_platform_service",
                         "platform_service_openoauth_credential_project",
                         "platform_harbor_openoauth_reconcile",
                     })
            return {"tools": [{"name": name} for name in names]}
        name = params["name"]
        args = params["arguments"]
        if name == "pg_re8ch_migration_preview":
            value = {"planHash": "a" * 64}
        elif name == "pg_re8ch_migration_apply":
            value = {"applied": True}
        elif name == "oauth_application_register_platform_service":
            service = args["service"]
            value = {
                "applicationId": "11111111-1111-4111-8111-111111111111",
                "credentialRef": "credential://open-oauth/re8ch/11111111-1111-4111-8111-111111111111",
                "projectionTarget": f"{service}-pg-identity-oauth",
            }
        elif name == "platform_service_openoauth_credential_project" and not args.get("apply"):
            value = {"planHash": "b" * 64}
        elif name == "platform_service_openoauth_credential_project":
            value = {"applied": True}
        elif name == "platform_harbor_openoauth_reconcile" and not args.get("apply"):
            value = {"planHash": "c" * 64}
        else:
            value = {"applied": True, "verified": True}
        return {"structuredContent": value}


def test_repair_uses_separate_tenant_and_admin_identities_without_material():
    FakeMCP.calls = []
    evidence = MODULE.run(
        "tenant-token", "admin-token",
        "https://github.com/re8ch/service-backend/issues/3673",
        "issue-3673-bootstrap-v1", "issue-3673-oauth-v1", mcp_factory=FakeMCP)
    assert evidence["credentialMaterialReturned"] is False
    assert evidence["migration"]["name"] == MODULE.MIGRATION_NAME
    assert evidence["oauth"]["harbor"]["verified"] is True
    registrations = [call for call in FakeMCP.calls
                     if call[2] == "tools/call" and
                     call[3]["name"] == "oauth_application_register_platform_service"]
    assert {call[1] for call in registrations} == {"re8ch"}
    projections = [call for call in FakeMCP.calls
                   if call[2] == "tools/call" and
                   call[3]["name"] == "platform_service_openoauth_credential_project"]
    assert {call[1] for call in projections} == {"admin"}
    assert "clientSecret" not in str(evidence)
