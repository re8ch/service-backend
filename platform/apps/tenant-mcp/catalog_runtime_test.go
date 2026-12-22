package main

import (
	"net/http/httptest"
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
