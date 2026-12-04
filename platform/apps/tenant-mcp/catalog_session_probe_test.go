package main

import (
	"context"
	"errors"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"net/http"
	"net/http/httptest"
	"net/url"
	"sync/atomic"
	"testing"
)

func TestCatalogSessionProbeCurrentOrganization(t *testing.T) {
	for _, organization := range []string{"re8ch", "other", "allow-admin", "backend-error"} {
		t.Run(organization, func(t *testing.T) {
			ms := mcp.NewServer(&mcp.Implementation{Name: "fixture", Version: "1"}, nil)
			mcp.AddTool(ms, &mcp.Tool{Name: "tenant_access_status"}, func(context.Context, *mcp.CallToolRequest, struct{}) (*mcp.CallToolResult, any, error) {
				reported := organization
				if reported == "allow-admin" || reported == "backend-error" {
					reported = "re8ch"
				}
				return nil, map[string]any{"authenticated": true, "tenantAuthorized": true, "organizationRef": reported}, nil
			})
			mcp.AddTool(ms, &mcp.Tool{Name: "platform_database_governance_inventory"}, func(context.Context, *mcp.CallToolRequest, struct{}) (*mcp.CallToolResult, any, error) {
				if organization == "allow-admin" {
					return nil, map[string]any{"allowed": true}, nil
				}
				if organization == "backend-error" {
					return nil, nil, errors.New("backend unavailable")
				}
				return nil, nil, errors.New("Admin database governance requires the active admin organization")
			})
			handler := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true})
			upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("Authorization") != "Bearer fixture-session" {
					http.Error(w, "unauthorized", 401)
					return
				}
				handler.ServeHTTP(w, r)
			}))
			defer upstream.Close()
			receipt, err := probeCatalogSession(context.Background(), identity{Tenant: "re8ch", Subject: "user", Token: "fixture-session"}, upstream.URL, upstream.Client().Transport)
			if (err == nil) != (organization == "re8ch") {
				t.Fatalf("organization=%s err=%v", organization, err)
			}
			if err == nil && (!receipt.AuthenticatedInvocation || !receipt.AdminInvocationDenied || receipt.CredentialMaterialReturned) {
				t.Fatal("invalid receipt")
			}
			t.Setenv("CATALOG_SESSION_ACCEPTANCE", "true")
			t.Setenv("PUBLIC_MCP_URL", "https://tools.service.re8ch.com/tenant-native/mcp")
			previous := http.DefaultTransport
			http.DefaultTransport = catalogProbeTestTransport{target: upstream.URL, base: upstream.Client().Transport, fallback: previous}
			defer func() { http.DefaultTransport = previous }()
			status := map[string]any{}
			caller := identity{Tenant: "re8ch", Subject: "user", Token: "fixture-session"}
			appendCatalogSessionAcceptance(context.Background(), caller, status)
			result := status["catalogAcceptance"].(map[string]any)
			if (result["status"] == "passed") != (organization == "re8ch") {
				t.Fatalf("incorrect stable status receipt: %v", result)
			}
			t.Setenv("PUBLIC_MCP_URL", catalogAcceptanceResource)
			appendCatalogSessionAcceptance(context.Background(), caller, status)
			if status["catalogAcceptance"].(map[string]any)["status"] != "failed" {
				t.Fatal("target allowed recursive acceptance")
			}
			t.Setenv("CATALOG_SESSION_ACCEPTANCE", "false")
			status = map[string]any{}
			appendCatalogSessionAcceptance(context.Background(), caller, status)
			if len(status) != 0 {
				t.Fatal("disabled acceptance changed normal status")
			}

		})
	}
}
func TestCatalogSessionProbeRejectsRedirect(t *testing.T) {
	var calls atomic.Int32
	target := httptest.NewTLSServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) { calls.Add(1) }))
	defer target.Close()
	source := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { http.Redirect(w, r, target.URL, 307) }))
	defer source.Close()
	_, err := probeCatalogSession(context.Background(), identity{Tenant: "re8ch", Subject: "user", Token: "fixture-session"}, source.URL, source.Client().Transport)
	if err == nil || calls.Load() != 0 {
		t.Fatal("redirect boundary failed")
	}
}

// Rewrites only the fixed acceptance resource to a local TLS fixture.
type catalogProbeTestTransport struct {
	target   string
	base     http.RoundTripper
	fallback http.RoundTripper
}

func (t catalogProbeTestTransport) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.String() != catalogAcceptanceResource && r.URL.String() != toolHiveCanaryResource {
		return t.fallback.RoundTrip(r)
	}
	request := r.Clone(r.Context())
	request.URL, _ = url.Parse(t.target)
	request.Host = request.URL.Host
	return t.base.RoundTrip(request)
}

func TestToolHiveCanaryUsesExistingSessionAndExactPrefix(t *testing.T) {
	ms := mcp.NewServer(&mcp.Implementation{Name: "toolhive-fixture", Version: "1"}, nil)
	mcp.AddTool(ms, &mcp.Tool{Name: "re8ch-catalog-runtime-backend_tenant_access_status"}, func(context.Context, *mcp.CallToolRequest, struct{}) (*mcp.CallToolResult, any, error) {
		return nil, map[string]any{"authenticated": true, "tenantAuthorized": true, "organizationRef": "re8ch"}, nil
	})
	mcp.AddTool(ms, &mcp.Tool{Name: "re8ch-catalog-runtime-backend_platform_database_governance_inventory"}, func(context.Context, *mcp.CallToolRequest, struct{}) (*mcp.CallToolResult, any, error) {
		return nil, nil, errors.New("Admin database governance requires the active admin organization")
	})
	handler := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true})
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer existing-session" {
			http.Error(w, "unauthorized", 401)
			return
		}
		handler.ServeHTTP(w, r)
	}))
	defer upstream.Close()
	transport := catalogProbeTestTransport{target: upstream.URL, base: upstream.Client().Transport, fallback: upstream.Client().Transport}
	for _, org := range []string{"re8ch", "other"} {
		receipt, err := probeCatalogSession(context.Background(), identity{Tenant: org, Token: "existing-session"}, toolHiveCanaryResource, transport)
		if (err == nil) != (org == "re8ch") {
			t.Fatalf("organization=%s receipt=%v err=%v", org, receipt, err)
		}
		if err == nil && (!receipt.OrganizationVerified || !receipt.AdminInvocationDenied || receipt.CredentialMaterialReturned) {
			t.Fatal("invalid ToolHive receipt")
		}
	}
	if catalogProbeToolName([]string{"untrusted_tenant_access_status"}, "tenant_access_status") != "" {
		t.Fatal("arbitrary workload accepted")
	}
}
