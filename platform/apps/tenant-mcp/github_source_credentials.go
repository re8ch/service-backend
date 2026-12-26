package main

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"regexp"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const githubSourcePurpose = "runtime-image-build"

const githubSourceGovernanceFallbackRepository = "re8ch/mobile-device-remote-operations"

var (
	githubSourceAPI  = "https://api.github.com"
	githubSourceHTTP = &http.Client{Timeout: 20 * time.Second}
	githubSourceKube = kubeRequest
	githubSourceNow  = time.Now
	githubSourceRepo = regexp.MustCompile(`^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$`)
	githubSourceRev  = regexp.MustCompile(`^[a-f0-9]{40}$`)
	githubSourceRef  = regexp.MustCompile(`^credential://github-source/([a-z0-9][a-z0-9._-]*)/([a-f0-9]{32})$`)
)

type githubSourceInput struct {
	Action              string `json:"action"`
	Repository          string `json:"repository"`
	Revision            string `json:"revision"`
	Purpose             string `json:"purpose"`
	RequestedTTLSeconds int    `json:"requested_ttl_seconds,omitempty"`
	CredentialRef       string `json:"credential_ref,omitempty"`
	IdempotencyKey      string `json:"idempotency_key"`
	Apply               bool   `json:"apply,omitempty"`
	PlanHash            string `json:"plan_hash,omitempty"`
}

func (s *server) registerGitHubSourceCredentialTool(ms *mcp.Server) {
	schema := json.RawMessage(`{"type":"object","properties":{"action":{"type":"string","enum":["issue","revoke"]},"repository":{"type":"string","pattern":"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$"},"revision":{"type":"string","pattern":"^[a-f0-9]{40}$"},"purpose":{"type":"string","enum":["runtime-image-build"]},"requested_ttl_seconds":{"type":"integer","minimum":60,"maximum":600,"default":600},"credential_ref":{"type":"string","pattern":"^credential://github-source/[a-z0-9][a-z0-9._-]*/[a-f0-9]{32}$"},"idempotency_key":{"type":"string","minLength":8,"maxLength":128},"apply":{"type":"boolean","default":false},"plan_hash":{"type":"string","pattern":"^[a-f0-9]{64}$"}},"required":["action","repository","revision","purpose","idempotency_key"],"additionalProperties":false}`)
	mcp.AddTool(ms, &mcp.Tool{
		Annotations: toolAnnotations("runtime_source_credential"),
		Name:        "runtime_source_credential",
		Description: "Admin-only preview, issuance, or revocation of a short-lived GitHub App source authorization bound to one reviewed repository, immutable revision, and runtime-image-build purpose. Apply requires the exact preview plan_hash; credential material is never returned.",
		InputSchema: schema,
	}, func(ctx context.Context, _ *mcp.CallToolRequest, args map[string]any) (*mcp.CallToolResult, any, error) {
		id, err := identityFrom(ctx)
		if err != nil {
			return nil, nil, err
		}
		if id.Service {
			return nil, nil, errors.New("Re8ch admin organization context required")
		}
		input := githubSourceInput{
			Action: asString(args, "action"), Repository: asString(args, "repository"),
			Revision: asString(args, "revision"), Purpose: asString(args, "purpose"),
			RequestedTTLSeconds: intValue(args["requested_ttl_seconds"]),
			CredentialRef:       asString(args, "credential_ref"), IdempotencyKey: asString(args, "idempotency_key"),
			Apply: flag(args, "apply", false), PlanHash: asString(args, "plan_hash"),
		}
		value, err := s.githubSourceCredential(ctx, id, input)
		return nil, value, err
	})
}

func githubSourceAllowed(tenant, repository string) bool {
	if tenant != "re8ch" || !githubSourceRepo.MatchString(repository) {
		return false
	}
	for _, candidate := range strings.Split(os.Getenv("GITHUB_SOURCE_REPOSITORIES"), ",") {
		if strings.TrimSpace(candidate) == repository {
			return true
		}
	}
	return false
}

func githubSourcePlan(tenant string, in githubSourceInput) (map[string]any, string, error) {
	if in.Action != "issue" && in.Action != "revoke" {
		return nil, "", errors.New("source credential action must be issue or revoke")
	}
	if !githubSourceAllowed(tenant, in.Repository) {
		return nil, "", errors.New("repository is not authorized for this tenant")
	}
	if !githubSourceRev.MatchString(in.Revision) || in.Purpose != githubSourcePurpose {
		return nil, "", errors.New("source credential requires an immutable revision and runtime-image-build purpose")
	}
	if len(in.IdempotencyKey) < 8 || len(in.IdempotencyKey) > 128 {
		return nil, "", errors.New("idempotency_key must contain 8 to 128 characters")
	}
	if in.RequestedTTLSeconds == 0 {
		in.RequestedTTLSeconds = 600
	}
	if in.RequestedTTLSeconds < 60 || in.RequestedTTLSeconds > 600 {
		return nil, "", errors.New("requested_ttl_seconds must be between 60 and 600")
	}
	plan := map[string]any{"tenantRef": tenant, "action": in.Action, "repository": in.Repository,
		"revision": in.Revision, "purpose": in.Purpose}
	if in.Action == "issue" {
		plan["requestedTtlSeconds"] = in.RequestedTTLSeconds
	} else {
		match := githubSourceRef.FindStringSubmatch(in.CredentialRef)
		if match == nil || match[1] != tenant {
			return nil, "", errors.New("credential_ref is outside the active tenant")
		}
		plan["credentialRef"] = in.CredentialRef
	}
	hash, err := platformMutationPlan("runtime-source-credential", plan)
	return plan, hash, err
}

func githubSourceRequest(ctx context.Context, method, path, token string, body any) (int, map[string]any, error) {
	var reader io.Reader
	if body != nil {
		encoded, _ := json.Marshal(body)
		reader = bytes.NewReader(encoded)
	}
	req, err := http.NewRequestWithContext(ctx, method, strings.TrimRight(githubSourceAPI, "/")+path, reader)
	if err != nil {
		return 0, nil, err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Accept", "application/vnd.github+json")
	req.Header.Set("X-GitHub-Api-Version", "2022-11-28")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	response, err := githubSourceHTTP.Do(req)
	if err != nil {
		return 0, nil, errors.New("GitHub source authorization is unavailable")
	}
	defer response.Body.Close()
	raw, _ := io.ReadAll(io.LimitReader(response.Body, 1<<20))
	value := map[string]any{}
	if len(raw) > 0 {
		_ = json.Unmarshal(raw, &value)
	}
	return response.StatusCode, value, nil
}

func githubSourceMint(ctx context.Context, tenant, repository string, ttl int) (map[string]any, error) {
	if !githubSourceAllowed(tenant, repository) {
		return nil, errors.New("repository is not authorized for this tenant")
	}
	capability, appID, err := githubSourceApp(tenant, repository)
	if err != nil {
		return nil, err
	}
	jwt, err := githubGovernanceJWT(capability)
	if err != nil {
		return nil, err
	}
	status, installation, err := githubSourceRequest(ctx, http.MethodGet, "/repos/"+repository+"/installation", jwt, nil)
	if err != nil || status/100 != 2 {
		return nil, fmt.Errorf("GitHub source installation lookup failed with HTTP %d", status)
	}
	installationID := int64(intValue(installation["id"]))
	if installationID <= 0 || strconv.FormatInt(int64(intValue(installation["app_id"])), 10) != appID {
		return nil, errors.New("GitHub source installation does not match the configured App")
	}
	name := strings.SplitN(repository, "/", 2)[1]
	status, issued, err := githubSourceRequest(ctx, http.MethodPost,
		fmt.Sprintf("/app/installations/%d/access_tokens", installationID), jwt,
		map[string]any{"repositories": []string{name}, "permissions": map[string]string{"contents": "read"}})
	if err != nil || status/100 != 2 {
		return nil, fmt.Errorf("GitHub source token request failed with HTTP %d", status)
	}
	token := asString(issued, "token")
	tokenExpires, err := time.Parse(time.RFC3339, asString(issued, "expires_at"))
	now := githubSourceNow().UTC()
	if err != nil || token == "" || !tokenExpires.After(now.Add(30*time.Second)) || tokenExpires.After(now.Add(3605*time.Second)) {
		return nil, errors.New("GitHub source token is expired or not short-lived")
	}
	permissions := object(issued["permissions"])
	if asString(permissions, "contents") != "read" {
		return nil, errors.New("GitHub source token is missing contents:read")
	}
	granted := make([]string, 0, len(permissions))
	for permission, level := range permissions {
		value, _ := level.(string)
		if (permission != "contents" && !(permission == "metadata" && value == "read")) || (permission == "contents" && value != "read") {
			return nil, errors.New("GitHub source token has excessive permissions")
		}
		granted = append(granted, permission+":"+value)
	}
	sort.Strings(granted)
	expires := now.Add(time.Duration(ttl) * time.Second)
	if tokenExpires.Before(expires) {
		expires = tokenExpires
	}
	return map[string]any{"token": token, "expiresAt": expires, "tokenExpiresAt": tokenExpires,
		"installationRef": fmt.Sprintf("github-installation://%s/%d", appID, installationID), "grantedPermissions": granted}, nil
}

func githubSourceApp(tenant, repository string) (string, string, error) {
	sourceAppID := strings.TrimSpace(os.Getenv("GITHUB_SOURCE_APP_ID"))
	sourcePrivateKey := strings.TrimSpace(os.Getenv("GITHUB_SOURCE_PRIVATE_KEY"))
	if sourceAppID != "" || sourcePrivateKey != "" {
		if sourceAppID == "" || sourcePrivateKey == "" {
			return "", "", errors.New("GitHub source credential is not configured")
		}
		return "source-read", sourceAppID, nil
	}
	fallback := strings.TrimSpace(os.Getenv("GITHUB_SOURCE_GOVERNANCE_FALLBACK_REPOSITORY"))
	if tenant != "re8ch" || repository != githubSourceGovernanceFallbackRepository || fallback != githubSourceGovernanceFallbackRepository {
		return "", "", errors.New("GitHub source credential is not configured")
	}
	appID := strings.TrimSpace(os.Getenv("GITHUB_GOVERNANCE_APP_ID"))
	if appID == "" || strings.TrimSpace(os.Getenv("GITHUB_GOVERNANCE_PRIVATE_KEY")) == "" {
		return "", "", errors.New("GitHub source credential is not configured")
	}
	return "governance", appID, nil
}

func githubSourceStore(ctx context.Context, tenant string, in githubSourceInput, minted map[string]any) (string, error) {
	id := newRef()
	reference := "credential://github-source/" + tenant + "/" + id
	expires := minted["expiresAt"].(time.Time).UTC().Format(time.RFC3339)
	manifest := map[string]any{"apiVersion": "v1", "kind": "Secret", "metadata": map[string]any{
		"name": "github-source-" + id, "namespace": "credential-broker",
		"labels": map[string]string{"credentials.re8ch.com/provider": "github-source", "credentials.re8ch.com/tenant": tenant,
			"credentials.re8ch.com/type": "installation-token", "credentials.re8ch.com/purpose": in.Purpose},
		"annotations": map[string]string{"credentials.re8ch.com/repository": in.Repository, "credentials.re8ch.com/revision": in.Revision,
			"credentials.re8ch.com/purpose": in.Purpose, "credentials.re8ch.com/installation-ref": asString(minted, "installationRef"),
			"credentials.re8ch.com/granted-permissions": strings.Join(githubSourceStringSlice(minted["grantedPermissions"]), ","),
			"credentials.re8ch.com/issued-at":           githubSourceNow().UTC().Format(time.RFC3339), "credentials.re8ch.com/expires-at": expires,
			"credentials.re8ch.com/revocation-state": "active"}},
		"type": "Opaque", "stringData": map[string]string{"token": asString(minted, "token")}}
	_, err := githubSourceKube(ctx, http.MethodPost, "/api/v1/namespaces/credential-broker/secrets", manifest)
	if err != nil {
		return "", errors.New("source credential projection failed")
	}
	return reference, nil
}

func githubSourceStringSlice(value any) []string {
	if direct, ok := value.([]string); ok {
		return direct
	}
	result := []string{}
	for _, item := range slice(value) {
		if text, ok := item.(string); ok {
			result = append(result, text)
		}
	}
	return result
}

func githubSourceSecret(ctx context.Context, tenant string, in githubSourceInput) (map[string]any, string, error) {
	match := githubSourceRef.FindStringSubmatch(in.CredentialRef)
	if match == nil || match[1] != tenant {
		return nil, "", errors.New("credential_ref is outside the active tenant")
	}
	path := "/api/v1/namespaces/credential-broker/secrets/github-source-" + match[2]
	secret, err := githubSourceKube(ctx, http.MethodGet, path, nil)
	if err != nil {
		return nil, "", errors.New("source credential is unavailable")
	}
	metadata := object(secret["metadata"])
	labels, annotations := object(metadata["labels"]), object(metadata["annotations"])
	if asString(labels, "credentials.re8ch.com/provider") != "github-source" || asString(labels, "credentials.re8ch.com/tenant") != tenant ||
		asString(labels, "credentials.re8ch.com/type") != "installation-token" || asString(labels, "credentials.re8ch.com/purpose") != in.Purpose ||
		asString(annotations, "credentials.re8ch.com/repository") != in.Repository || asString(annotations, "credentials.re8ch.com/revision") != in.Revision ||
		asString(annotations, "credentials.re8ch.com/purpose") != in.Purpose || asString(annotations, "credentials.re8ch.com/revocation-state") != "active" {
		return nil, "", errors.New("source credential ownership or source plan mismatch")
	}
	permissions := strings.Split(asString(annotations, "credentials.re8ch.com/granted-permissions"), ",")
	if len(permissions) == 0 || permissions[0] == "" {
		return nil, "", errors.New("source credential permissions are unavailable")
	}
	for _, permission := range permissions {
		if permission != "contents:read" && permission != "metadata:read" {
			return nil, "", errors.New("source credential permissions are excessive")
		}
	}
	encoded := asString(object(secret["data"]), "token")
	raw, err := base64.StdEncoding.DecodeString(encoded)
	if err != nil || len(raw) == 0 {
		return nil, "", errors.New("source credential material is unavailable")
	}
	return map[string]any{"token": string(raw), "installationRef": asString(annotations, "credentials.re8ch.com/installation-ref"),
		"expiresAt": asString(annotations, "credentials.re8ch.com/expires-at"), "grantedPermissions": permissions}, path, nil
}

func githubSourceRevoke(ctx context.Context, token string) error {
	status, _, err := githubSourceRequest(ctx, http.MethodDelete, "/installation/token", token, nil)
	if err != nil {
		return err
	}
	if status != http.StatusNoContent && status != http.StatusUnauthorized && status != http.StatusNotFound {
		return fmt.Errorf("GitHub source token revocation returned HTTP %d", status)
	}
	return nil
}

func (s *server) githubSourceCredential(ctx context.Context, id identity, in githubSourceInput) (map[string]any, error) {
	if id.Tenant != "re8ch" || id.Role != "admin" {
		return nil, errors.New("Re8ch admin organization context required")
	}
	if in.RequestedTTLSeconds == 0 {
		in.RequestedTTLSeconds = 600
	}
	plan, planHash, err := githubSourcePlan(id.Tenant, in)
	if err != nil {
		return nil, err
	}
	preview := map[string]any{"applied": false, "tenantRef": id.Tenant, "plan": plan, "planHash": planHash, "credentialMaterialReturned": false}
	if !in.Apply {
		return preview, nil
	}
	if in.PlanHash != planHash {
		return nil, errors.New("apply requires the exact plan_hash returned by preview")
	}
	requestHash, _ := canonicalHash(plan)
	tx, err := s.ledger.Begin()
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()
	var storedHash, storedResult string
	err = tx.QueryRow(`SELECT request_hash,result_json FROM operations WHERE tenant_ref=? AND idempotency_key=?`, id.Tenant, in.IdempotencyKey).Scan(&storedHash, &storedResult)
	if err == nil {
		if storedHash != requestHash {
			return nil, errors.New("idempotency_key is already bound to another source plan")
		}
		var result map[string]any
		if json.Unmarshal([]byte(storedResult), &result) != nil {
			return nil, errors.New("stored source credential audit is invalid")
		}
		if in.Action == "issue" {
			expires, parseErr := time.Parse(time.RFC3339, asString(result, "expiresAt"))
			if parseErr != nil || !expires.After(githubSourceNow().Add(30*time.Second)) {
				return nil, errors.New("idempotent source authorization is expired; use a new idempotency_key")
			}
		}
		result["idempotentReplay"] = true
		return result, nil
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return nil, err
	}
	operationID := "op_" + newRef()
	result := map[string]any{"operationId": operationID, "tenantRef": id.Tenant, "repository": in.Repository,
		"revision": in.Revision, "purpose": in.Purpose, "applied": true, "planHash": planHash,
		"credentialMaterialReturned": false, "idempotentReplay": false, "actorRef": id.Subject}
	var cleanup func()
	if in.Action == "issue" {
		minted, mintErr := githubSourceMint(ctx, id.Tenant, in.Repository, in.RequestedTTLSeconds)
		if mintErr != nil {
			return nil, mintErr
		}
		reference, storeErr := githubSourceStore(ctx, id.Tenant, in, minted)
		if storeErr != nil {
			_ = githubSourceRevoke(ctx, asString(minted, "token"))
			return nil, storeErr
		}
		cleanup = func() {
			_ = githubSourceRevoke(ctx, asString(minted, "token"))
			match := githubSourceRef.FindStringSubmatch(reference)
			if match != nil {
				_, _ = githubSourceKube(ctx, http.MethodDelete, "/api/v1/namespaces/credential-broker/secrets/github-source-"+match[2], nil)
			}
		}
		result["credentialRef"] = reference
		result["installationRef"] = minted["installationRef"]
		result["grantedPermissions"] = minted["grantedPermissions"]
		result["issuedAt"] = githubSourceNow().UTC().Format(time.RFC3339)
		result["expiresAt"] = minted["expiresAt"].(time.Time).UTC().Format(time.RFC3339)
	} else {
		material, path, readErr := githubSourceSecret(ctx, id.Tenant, in)
		if readErr != nil {
			return nil, readErr
		}
		if revokeErr := githubSourceRevoke(ctx, asString(material, "token")); revokeErr != nil {
			return nil, revokeErr
		}
		if _, deleteErr := githubSourceKube(ctx, http.MethodDelete, path, nil); deleteErr != nil {
			return nil, errors.New("source credential Secret deletion failed")
		}
		result["credentialRef"] = in.CredentialRef
		result["revoked"] = true
		result["installationRef"] = material["installationRef"]
		result["grantedPermissions"] = material["grantedPermissions"]
		result["expiresAt"] = material["expiresAt"]
	}
	result["auditRef"] = "operation://" + id.Tenant + "/" + operationID
	resultJSON, _ := canonicalJSON(result)
	planJSON, _ := canonicalJSON(plan)
	_, err = tx.Exec(`INSERT INTO operations(operation_id,tenant_ref,resource_ref,action,idempotency_key,request_hash,before_json,after_json,result_json,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)`, operationID, id.Tenant,
		asString(result, "credentialRef"), "github_source_credential_"+in.Action, in.IdempotencyKey, requestHash,
		nil, string(planJSON), string(resultJSON), stamp())
	if err == nil {
		err = tx.Commit()
	}
	if err != nil {
		if cleanup != nil {
			cleanup()
		}
		return nil, err
	}
	return result, nil
}
