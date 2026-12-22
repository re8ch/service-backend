package main

import (
	"encoding/json"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestCatalogRuntimeSurface(t *testing.T) {
	t.Setenv("SOURCE_CREDENTIAL_REVOKE_CLIENT", githubSourceCleanupClient)
	h := testServer(t).catalogRuntimeHandler()
	for _, tc := range []struct {
		method, path string
		status       int
	}{
		{"GET", "/livez", 200}, {"GET", "/readyz", 503}, {"GET", "/metrics", 200},
		{"GET", "/.well-known/oauth-protected-resource/mcp", 200},
		{"POST", "/internal/source-credentials/revoke", 401}, {"POST", "/mcp", 401}, {"POST", "/internal/openapi/mcp", 400},
		{"POST", "/tenant-plugin/mcp", 404}, {"POST", "/pg-re8ch/mcp", 404}, {"POST", "/plugin/mcp", 404}, {"POST", "/internal/dynamic-skills", 404}, {"POST", "/oauth/token", 404}, {"GET", "/internal/mcp/catalog", 404},
	} {
		w := httptest.NewRecorder()
		h.ServeHTTP(w, httptest.NewRequest(tc.method, tc.path, nil))
		if w.Code != tc.status {
			t.Errorf("%s got %d expected %d", tc.path, w.Code, tc.status)
		}
	}
}

func TestCatalogRuntimeStrataDiscovery(t *testing.T) {
	t.Setenv("SERVICE_API_TOKEN", "backend-secret")
	h := testServer(t).catalogRuntimeHandler()
	req := httptest.NewRequest("POST", "/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}`))
	req.Header.Set("Authorization", "Bearer backend-secret")
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	w := httptest.NewRecorder()
	h.ServeHTTP(w, req)
	var body struct {
		Result struct {
			Tools      []struct{ Name string }
			NextCursor string
		}
	}
	if w.Code != 200 || json.Unmarshal(w.Body.Bytes(), &body) != nil || body.Result.NextCursor != "" {
		t.Fatal(w.Code, w.Body.String())
	}
	required := map[string]bool{"tenant_access_status": true, "service_instance_list": true, "runtime_image_catalog": true}
	for _, tool := range body.Result.Tools {
		if !required[tool.Name] && tool.Name != "tenant_organization_context_select" && tool.Name != "tenant_organization_context_list" && tool.Name != "tenant_credits_wallets_list" {
			t.Errorf("unexpected tool %s", tool.Name)
		}
		delete(required, tool.Name)
	}
	if len(required) > 0 {
		t.Fatal("missing Strata tools", required)
	}
	if _, err := runtimeImageOperation("runtime_image_catalog", map[string]any{"action": "delete_tag"}); err == nil {
		t.Fatal("write accepted")
	}
}
