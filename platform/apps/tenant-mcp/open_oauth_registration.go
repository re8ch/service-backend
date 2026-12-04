package main

import (
	"context"
	"errors"
	"net/url"
	"sort"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type oauthApplicationRegisterInput struct {
	Name         string   `json:"name" jsonschema:"Application name, 1 to 120 characters"`
	RedirectURIs []string `json:"redirectUris" jsonschema:"One to 20 unique exact HTTPS redirect URIs"`
	ClientURI    string   `json:"clientUri,omitempty" jsonschema:"Optional exact HTTPS application homepage"`
	OperationKey string   `json:"operationKey" jsonschema:"Idempotency key, 8 to 128 trimmed characters"`
	Apply        bool     `json:"apply,omitempty" jsonschema:"False previews; true registers the public PKCE client"`
	PlanHash     string   `json:"planHash,omitempty" jsonschema:"Exact planHash returned by the preview"`
}

type oauthApplicationRegistration struct {
	ID           string   `json:"applicationId"`
	ClientID     string   `json:"clientId"`
	Owner        string   `json:"ownerOrgRef"`
	Lifecycle    string   `json:"lifecycle"`
	ClientType   string   `json:"clientType"`
	PKCERequired bool     `json:"pkceRequired"`
	RedirectURIs []string `json:"redirectUris"`
	Name         string   `json:"name"`
	ClientURI    string   `json:"clientUri"`
	Secret       string   `json:"clientSecret"`
	SecretIssued bool     `json:"clientSecretIssued"`
	Idempotent   bool     `json:"idempotentReplay"`
}

type oauthApplicationReadback struct {
	ID           string   `json:"application_id"`
	Owner        string   `json:"owner_org_ref"`
	Name         string   `json:"name"`
	ClientURI    string   `json:"client_uri"`
	ClientType   string   `json:"client_type"`
	PKCERequired bool     `json:"pkce_required"`
	Lifecycle    string   `json:"lifecycle"`
	RedirectURIs []string `json:"redirect_uris"`
}

func exactOAuthHTTPS(raw string) bool {
	if raw == "" || len(raw) > 2048 || strings.TrimSpace(raw) != raw || strings.Contains(raw, "*") {
		return false
	}
	parsed, err := url.Parse(raw)
	return err == nil && parsed.Scheme == "https" && parsed.Hostname() != "" &&
		parsed.User == nil && parsed.Fragment == "" && parsed.Opaque == ""
}

func normalizeOAuthRegistration(in oauthApplicationRegisterInput) (oauthApplicationRegisterInput, error) {
	in.Name = strings.TrimSpace(in.Name)
	if in.Name == "" || len(in.Name) > 120 || strings.TrimSpace(in.OperationKey) != in.OperationKey ||
		len(in.OperationKey) < 8 || len(in.OperationKey) > 128 || len(in.RedirectURIs) < 1 || len(in.RedirectURIs) > 20 {
		return in, errors.New("name, one to 20 exact redirects, and 8 to 128 character operationKey required")
	}
	if in.ClientURI != "" && !exactOAuthHTTPS(in.ClientURI) {
		return in, errors.New("clientUri must be an exact HTTPS URL")
	}
	redirects := append([]string(nil), in.RedirectURIs...)
	sort.Strings(redirects)
	for i, redirect := range redirects {
		if !exactOAuthHTTPS(redirect) || (i > 0 && redirect == redirects[i-1]) {
			return in, errors.New("redirectUris must be unique exact HTTPS URLs")
		}
	}
	in.RedirectURIs = redirects
	return in, nil
}

func oauthRegistrationPlan(id identity, org string, in oauthApplicationRegisterInput) (string, error) {
	return canonicalHash(map[string]any{
		"tool": "oauth_application_register", "actor": id.Subject, "organizationRef": org,
		"name": in.Name, "redirectUris": in.RedirectURIs, "clientUri": in.ClientURI,
		"clientType": "public", "pkceRequired": true, "operationKey": in.OperationKey,
	})
}

func registerOAuthApplication(ctx context.Context, in oauthApplicationRegisterInput) (map[string]any, error) {
	id, err := ownerScopedIdentityFrom(ctx)
	if err != nil || id.Token == "" {
		return nil, errors.New("an authenticated human organization member is required")
	}
	org := id.OrganizationRef
	if org == "" {
		org = id.Tenant
	}
	if !tenantName.MatchString(org) {
		return nil, errors.New("active organization is invalid")
	}
	in, err = normalizeOAuthRegistration(in)
	if err != nil {
		return nil, err
	}
	planHash, err := oauthRegistrationPlan(id, org, in)
	if err != nil {
		return nil, err
	}
	result := map[string]any{
		"applied": false, "ownerOrgRef": org, "name": in.Name,
		"redirectUris": in.RedirectURIs, "clientUri": in.ClientURI,
		"clientType": "public", "pkceRequired": true, "operationKey": in.OperationKey,
		"planHash": planHash, "credentialMaterialReturned": false,
	}
	if !in.Apply {
		return result, nil
	}
	if in.PlanHash != planHash {
		return nil, errors.New("apply requires the exact reviewed OAuth registration plan")
	}
	var created oauthApplicationRegistration
	err = oauthLifecycleRPC(ctx, id.Token, "create_oauth_application", map[string]any{
		"p_name": in.Name, "p_redirect_uris": in.RedirectURIs,
		"p_operation_key": in.OperationKey, "p_client_uri": nilIfEmpty(in.ClientURI),
		"p_client_type": "public", "p_token_endpoint_auth_method": "none",
	}, &created)
	if err != nil {
		return nil, err
	}
	if !oauthApplicationID.MatchString(created.ClientID) || created.ID != created.ClientID ||
		created.Owner != org || created.Lifecycle != "active" || created.ClientType != "public" ||
		!created.PKCERequired || created.Secret != "" || created.SecretIssued {
		return nil, errors.New("OpenOAuth registration acknowledgement mismatch")
	}
	readback, err := readOAuthRegistration(ctx, id, created.ClientID)
	if err != nil || readback.Owner != org || readback.Name != in.Name ||
		readback.ClientURI != in.ClientURI || !sameStrings(readback.RedirectURIs, in.RedirectURIs) {
		return nil, errors.New("OpenOAuth registration readback mismatch")
	}
	result["applicationId"], result["clientId"], result["applied"] = created.ClientID, created.ClientID, true
	result["idempotentReplay"] = created.Idempotent
	return result, nil
}

func nilIfEmpty(value string) any {
	if value == "" {
		return nil
	}
	return value
}

func sameStrings(left, right []string) bool {
	if len(left) != len(right) {
		return false
	}
	for i := range left {
		if left[i] != right[i] {
			return false
		}
	}
	return true
}

func readOAuthRegistration(ctx context.Context, id identity, applicationID string) (oauthApplicationRegistration, error) {
	var applications []oauthApplicationReadback
	if err := oauthLifecycleRPC(ctx, id.Token, "my_oauth_applications", map[string]any{}, &applications); err != nil {
		return oauthApplicationRegistration{}, err
	}
	for _, application := range applications {
		if application.ID == applicationID {
			sort.Strings(application.RedirectURIs)
			return oauthApplicationRegistration{
				ID: application.ID, ClientID: application.ID, Owner: application.Owner,
				Name: application.Name, ClientURI: application.ClientURI,
				ClientType: application.ClientType, PKCERequired: application.PKCERequired,
				Lifecycle: application.Lifecycle, RedirectURIs: application.RedirectURIs,
			}, nil
		}
	}
	return oauthApplicationRegistration{}, errors.New("registered OAuth application was not readable")
}

func registerOAuthApplicationTool(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{
		Name:        "oauth_application_register",
		Description: "Preview or register one active-organization-owned public OAuth application with exact HTTPS redirects and mandatory PKCE. Apply requires the exact planHash and never returns credential material.",
		Annotations: toolAnnotations("oauth_application_register"),
	}, func(ctx context.Context, _ *mcp.CallToolRequest, in oauthApplicationRegisterInput) (*mcp.CallToolResult, any, error) {
		result, err := registerOAuthApplication(ctx, in)
		return nil, result, err
	})
}
