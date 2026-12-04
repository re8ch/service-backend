package main

import (
	"context"
	"errors"
	"fmt"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"net/http"
	"net/http/httptest"
	"os"
	"sync/atomic"
	"testing"
)

// Explicitly opted-in local consumer harness; never compiled into the runtime.
func TestCatalogBrowserHarness(t *testing.T) {
	if os.Getenv("CATALOG_BROWSER_ACCEPTANCE") != "1" {
		t.Skip("manual Chrome acceptance harness")
	}
	s := catalogFixture(t)
	upstream := mcp.NewServer(&mcp.Implementation{Name: "local-orders", Version: "1"}, nil)
	mcp.AddTool(upstream, &mcp.Tool{Name: "list_orders", InputSchema: map[string]any{"type": "object"}}, func(context.Context, *mcp.CallToolRequest, map[string]any) (*mcp.CallToolResult, any, error) {
		return nil, map[string]any{"orders": []string{"local-canary"}}, nil
	})
	backend := httptest.NewTLSServer(mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return upstream }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true}))
	defer backend.Close()
	previousTransport := http.DefaultTransport
	http.DefaultTransport = backend.Client().Transport
	defer func() { http.DefaultTransport = previousTransport }()
	s.modules = &platformRegistry{entries: map[string]*platformModule{"orders": {backend: platformBackend{URL: backend.URL, AuthMode: "none"}}}}
	s.modulesOnce.Do(func() {})
	id := identity{Tenant: "acme", Subject: "local-user", Token: "local-fixture-session"}
	ms := mcp.NewServer(&mcp.Implementation{Name: "local-catalog", Version: "1"}, nil)
	ms.AddReceivingMiddleware(catalogEpochMiddleware)
	s.registerTenantAccessStatusTool(ms)
	s.registerCatalogSessionProbe(ms)
	s.catalogServers = &activeMCPServers{entries: map[string]*activeMCPServer{"local": {server: ms, identity: id, requests: 1}}}

	probeServer := mcp.NewServer(&mcp.Implementation{Name: "local-session-probe", Version: "1"}, nil)
	mcp.AddTool(probeServer, &mcp.Tool{Name: "tenant_access_status"}, func(context.Context, *mcp.CallToolRequest, struct{}) (*mcp.CallToolResult, any, error) {
		return nil, map[string]any{"authenticated": true, "tenantAuthorized": true, "organizationRef": "acme"}, nil
	})
	mcp.AddTool(probeServer, &mcp.Tool{Name: "platform_database_governance_inventory"}, func(context.Context, *mcp.CallToolRequest, struct{}) (*mcp.CallToolResult, any, error) {
		return nil, nil, errors.New("Admin database governance requires the active admin organization")
	})
	probeHandler := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return probeServer }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true})
	probeBackend := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer local-fixture-session" {
			http.Error(w, "unauthorized", 401)
			return
		}
		probeHandler.ServeHTTP(w, r)
	}))
	defer probeBackend.Close()
	t.Setenv("CATALOG_SESSION_ACCEPTANCE", "true")
	t.Setenv("PUBLIC_MCP_URL", "https://tools.service.re8ch.com/tenant-native/mcp")
	http.DefaultTransport = catalogProbeTestTransport{target: probeBackend.URL, base: probeBackend.Client().Transport, fallback: backend.Client().Transport}

	var revision string
	var publication atomic.Uint64
	mux := http.NewServeMux()

	mux.HandleFunc("POST /publish", func(w http.ResponseWriter, r *http.Request) {
		d := customCatalogDefinition("orders", backend.URL, "acme")
		// Use an actual TLS MCP upstream inside the hermetic local fixture.
		d.Endpoint = backend.URL
		d.Tools = []mcpCatalogTool{{Name: "orders_search", UpstreamName: "list_orders", InputSchema: map[string]any{"type": "object"}}}
		result, err := s.applyMCPCatalog(r.Context(), mcpCatalogCommand{Action: "apply", TenantRef: "acme", OperationKey: fmt.Sprintf("browser-publish-%d", publication.Add(1)), Definition: &d}, "operator")
		if err != nil {
			t.Error(err)
			http.Error(w, err.Error(), 500)
			return
		}
		revision = result["revision"].(string)
		writeJSON(w, 200, result)
	})
	// The fixture trust root is limited to this test process.
	s.modules.entries["orders"].backend.URL = backend.URL
	mux.HandleFunc("POST /revoke", func(w http.ResponseWriter, r *http.Request) {
		result, err := s.applyMCPCatalog(r.Context(), mcpCatalogCommand{Action: "withdraw", TenantRef: "acme", OperationKey: "browser-revoke-" + revision, Revision: revision}, "operator")
		if err != nil {
			http.Error(w, err.Error(), 500)
			return
		}
		writeJSON(w, 200, result)
	})
	handler := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true})
	mux.Handle("/mcp", http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		caller := id
		if r.Header.Get("X-Test-Tenant") == "other" {
			caller.Tenant = "other"
		}
		handler.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, caller)))
	}))
	mux.HandleFunc("/", func(w http.ResponseWriter, r *http.Request) {
		http.ServeFile(w, r, "testdata/catalog-browser/index.html")
	})
	t.Log("local harness http://127.0.0.1:19483")
	t.Fatal(http.ListenAndServe("127.0.0.1:19483", mux))
}
