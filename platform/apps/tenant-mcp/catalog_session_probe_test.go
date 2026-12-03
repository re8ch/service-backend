package main

import (
	"context"
	"errors"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"net/http"
	"net/http/httptest"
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
