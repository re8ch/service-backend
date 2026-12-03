package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"reflect"
	"testing"
)

func oauthRegistrationContext() context.Context {
	return context.WithValue(context.Background(), identityKey{}, identity{
		Subject: "user-1", Token: "human-token", Tenant: "re8ch",
		OrganizationRef: "re8ch", Role: "admin",
	})
}

func TestOAuthApplicationRegistrationPreviewAndApply(t *testing.T) {
	const applicationID = "123e4567-e89b-42d3-a456-426614174000"
	calls := 0
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.Header.Get("Authorization") != "Bearer human-token" {
			t.Fatalf("missing human authorization")
		}
		switch r.URL.Path {
		case "/rpc/create_oauth_application":
			var input map[string]any
			if json.NewDecoder(r.Body).Decode(&input) != nil {
				t.Fatal("invalid registration body")
			}
			if input["p_client_type"] != "public" || input["p_token_endpoint_auth_method"] != "none" ||
				input["p_operation_key"] != "issue-3005-mobile-control" {
				t.Fatalf("unsafe registration: %#v", input)
			}
			redirects, _ := input["p_redirect_uris"].([]any)
			if !reflect.DeepEqual(redirects, []any{
				"https://re8ch-mobile-control-gateway.apps.re8ch.com/oauth/callback",
				"https://re8ch-mobile-control-gateway.apps.re8ch.com/oauth/complete",
			}) {
				t.Fatalf("redirects were not normalized: %#v", redirects)
			}
			writeJSON(w, http.StatusOK, map[string]any{
				"applicationId": applicationID, "clientId": applicationID,
				"ownerOrgRef": "re8ch", "lifecycle": "active", "clientType": "public",
				"pkceRequired": true, "clientSecretIssued": false, "idempotentReplay": false,
			})
		case "/rpc/my_oauth_applications":
			writeJSON(w, http.StatusOK, []map[string]any{{
				"application_id": applicationID, "owner_org_ref": "re8ch",
				"name": "RE8CH Mobile Control", "client_uri": "https://re8ch-mobile-control-gateway.apps.re8ch.com",
				"client_type": "public", "pkce_required": true, "lifecycle": "active",
				"redirect_uris": []string{
					"https://re8ch-mobile-control-gateway.apps.re8ch.com/oauth/callback",
					"https://re8ch-mobile-control-gateway.apps.re8ch.com/oauth/complete",
				},
			}})
		default:
			t.Fatalf("unexpected RPC: %s", r.URL.Path)
		}
	}))
	defer upstream.Close()
	original := openOAuthHTTPClient
	openOAuthHTTPClient = upstream.Client()
	t.Cleanup(func() { openOAuthHTTPClient = original })
	t.Setenv("OPEN_OAUTH_URL", upstream.URL)

	input := oauthApplicationRegisterInput{
		Name: "RE8CH Mobile Control",
		RedirectURIs: []string{
			"https://re8ch-mobile-control-gateway.apps.re8ch.com/oauth/complete",
			"https://re8ch-mobile-control-gateway.apps.re8ch.com/oauth/callback",
		},
		ClientURI:    "https://re8ch-mobile-control-gateway.apps.re8ch.com",
		OperationKey: "issue-3005-mobile-control",
	}
	preview, err := registerOAuthApplication(oauthRegistrationContext(), input)
	if err != nil || calls != 0 || preview["applied"] != false || preview["planHash"] == "" {
		t.Fatalf("unsafe preview: %#v calls=%d err=%v", preview, calls, err)
	}
	input.Apply, input.PlanHash = true, preview["planHash"].(string)
	result, err := registerOAuthApplication(oauthRegistrationContext(), input)
	if err != nil || calls != 2 || result["clientId"] != applicationID ||
		result["credentialMaterialReturned"] != false || result["applied"] != true {
		t.Fatalf("registration failed: %#v calls=%d err=%v", result, calls, err)
	}
}

func TestOAuthApplicationRegistrationRejectsUnsafeInputs(t *testing.T) {
	base := oauthApplicationRegisterInput{
		Name: "safe", RedirectURIs: []string{"https://example.com/callback"},
		OperationKey: "issue-3005-safe",
	}
	tests := []oauthApplicationRegisterInput{
		{Name: base.Name, OperationKey: base.OperationKey, RedirectURIs: []string{"http://example.com/callback"}},
		{Name: base.Name, OperationKey: base.OperationKey, RedirectURIs: []string{"https://*.example.com/callback"}},
		{Name: base.Name, OperationKey: base.OperationKey, RedirectURIs: []string{"https://example.com/callback", "https://example.com/callback"}},
		{Name: base.Name, OperationKey: base.OperationKey, RedirectURIs: base.RedirectURIs, ClientURI: "https://user@example.com"},
		{Name: base.Name, OperationKey: "short", RedirectURIs: base.RedirectURIs},
	}
	for _, input := range tests {
		if _, err := registerOAuthApplication(oauthRegistrationContext(), input); err == nil {
			t.Fatalf("unsafe input accepted: %#v", input)
		}
	}
}

func TestOAuthApplicationRegistrationRejectsSecretAndOwnerMismatch(t *testing.T) {
	for _, response := range []map[string]any{
		{"ownerOrgRef": "other", "clientSecretIssued": false},
		{"ownerOrgRef": "re8ch", "clientSecretIssued": true, "clientSecret": "must-not-cross"},
	} {
		t.Run(response["ownerOrgRef"].(string), func(t *testing.T) {
			upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				for key, value := range map[string]any{
					"applicationId": "123e4567-e89b-42d3-a456-426614174000",
					"clientId":      "123e4567-e89b-42d3-a456-426614174000",
					"lifecycle":     "active", "clientType": "public", "pkceRequired": true,
				} {
					response[key] = value
				}
				writeJSON(w, http.StatusOK, response)
			}))
			defer upstream.Close()
			original := openOAuthHTTPClient
			openOAuthHTTPClient = upstream.Client()
			t.Cleanup(func() { openOAuthHTTPClient = original })
			t.Setenv("OPEN_OAUTH_URL", upstream.URL)
			input := oauthApplicationRegisterInput{
				Name: "safe", RedirectURIs: []string{"https://example.com/callback"},
				OperationKey: "issue-3005-reject", Apply: false,
			}
			preview, err := registerOAuthApplication(oauthRegistrationContext(), input)
			if err != nil {
				t.Fatal(err)
			}
			input.Apply, input.PlanHash = true, preview["planHash"].(string)
			if _, err = registerOAuthApplication(oauthRegistrationContext(), input); err == nil {
				t.Fatal("unsafe acknowledgement accepted")
			}
		})
	}
}
