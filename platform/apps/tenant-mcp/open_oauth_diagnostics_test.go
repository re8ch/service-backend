package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestOAuthLifecycleRejectionDiagnosticsAreAllowlisted(t *testing.T) {
	const marker = "confidential-native-marker-never-return"
	for _, tc := range []struct{ name, body, code string }{
		{"sqlstate", `{"code":"42501","message":"` + marker + `","details":"` + marker + `","hint":"` + marker + `","extra":"` + marker + `"}`, "42501"},
		{"postgrest", `{"code":"PGRST202","message":"` + marker + `"}`, "PGRST202"},
		{"invalid-code", `{"code":"` + marker + `","message":"` + marker + `"}`, ""},
		{"lowercase-code", `{"code":"42p01","message":"` + marker + `"}`, ""},
		{"code-suffix", `{"code":"PGRST202-secret","message":"` + marker + `"}`, ""},
		{"code-newline", `{"code":"42501\n` + marker + `"}`, ""},
		{"numeric-code", `{"code":42501,"message":"` + marker + `"}`, ""},
		{"non-json", "<html>" + marker + "</html>", ""},
		{"trailing-json", `{"code":"42501"}{"secret":"` + marker + `"}`, ""},
		{"oversized", `{"code":"42501","message":"` + strings.Repeat(marker, 200) + `"}`, ""},
	} {
		t.Run(tc.name, func(t *testing.T) {
			upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				w.Header().Set("X-Confidential-Diagnostic", marker)
				w.WriteHeader(http.StatusForbidden)
				_, _ = w.Write([]byte(tc.body))
			}))
			defer upstream.Close()
			old := openOAuthHTTPClient
			openOAuthHTTPClient = upstream.Client()
			t.Cleanup(func() { openOAuthHTTPClient = old })
			t.Setenv("OPEN_OAUTH_URL", upstream.URL)
			var output map[string]any
			err := oauthLifecycleRPC(context.Background(), "human-token", "set_oauth_application_lifecycle", map[string]any{}, &output)
			want := "OAuth lifecycle operation rejected (HTTP 403)"
			if tc.code != "" {
				want = "OAuth lifecycle operation rejected (HTTP 403; code " + tc.code + ")"
			}
			if err == nil || err.Error() != want || strings.Contains(err.Error(), marker) {
				t.Fatalf("unexpected safe diagnostic: %v", err)
			}
		})
	}
}
