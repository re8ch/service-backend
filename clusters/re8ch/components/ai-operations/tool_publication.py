"""Verified-organization metadata publication; installation readiness is separate."""

import uuid

from invocation_token_issuer import AuthorityUnavailable, _json_request


def publication_rpc_url(binding_url):
    from invocation_token_issuer import collaboration_authority_url
    resolved = collaboration_authority_url(binding_url)
    return resolved.removesuffix("resolve_collaboration_invocation") + "plan_apply_tool_publication" if resolved else ""


def plan_apply(authority, request):
    allowed = {"action", "subjectToken", "definition", "expectedVersion", "planHash", "idempotencyKey"}
    if not isinstance(request, dict) or request.keys() - allowed:
        raise ValueError("invalid publication fields")
    token = request.get("subjectToken")
    if not isinstance(token, str) or not token or len(token) > 16384:
        raise PermissionError("normal user session required")
    if request.get("action") not in ("plan", "apply"):
        raise ValueError("invalid publication action")
    if type(request.get("expectedVersion")) is not int or request["expectedVersion"] < 0:
        raise ValueError("invalid expected publication version")
    rpc = publication_rpc_url(authority.binding_authority_url)
    if not rpc or not authority.binding_authority_token:
        raise AuthorityUnavailable("publication authority unavailable")
    auth = {"Authorization": "Bearer " + token}
    user = _json_request(authority.identity_user_url, headers=auth)
    try:
        subject = uuid.UUID(user.get("id"))
        if subject.int == 0:
            raise ValueError()
    except (ValueError, TypeError, AttributeError):
        raise PermissionError("verified user UUID required") from None
    contexts = _json_request(authority.identity_contexts_url, body={}, headers=auth)
    if not isinstance(contexts, list):
        raise PermissionError("active organization unavailable")
    active = [item for item in contexts if isinstance(item, dict) and item.get("is_active") is True]
    if (len(active) != 1 or active[0].get("tenant_role") not in ("operator", "admin")
            or active[0].get("tenant_ref") == "admin"):
        raise PermissionError("active organization publisher role required")
    result = _json_request(rpc, body={
        "p_action": request["action"], "p_verified_subject": str(subject),
        "p_active_org_ref": active[0].get("tenant_ref"), "p_definition": request.get("definition"),
        "p_expected_version": request["expectedVersion"], "p_plan_hash": request.get("planHash", ""),
        "p_idempotency_key": request.get("idempotencyKey", ""),
    }, headers={"Authorization": "Bearer " + authority.binding_authority_token})
    fields = {"state", "ownerOrgRef", "publicationRef", "revisionRef", "definitionSha256", "planHash",
              "expectedVersion", "version", "installationState", "credentialMaterialReturned"}
    if (not isinstance(result, dict) or set(result) != fields or result.get("ownerOrgRef") != active[0].get("tenant_ref")
            or result.get("state") != ("planned" if request["action"] == "plan" else "published")
            or result.get("installationState") != "uninstalled" or result.get("credentialMaterialReturned") is not False):
        raise AuthorityUnavailable("invalid publication receipt")
    return result
