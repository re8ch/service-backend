package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestAgentProductCallerBearerAndNoRedirect(t *testing.T) {
	calls := 0
	provider := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.Header.Get("Authorization") != "Bearer original-verified" {
			t.Error("caller bearer lost")
		}
		if r.Header.Get("X-Tenant") != "" {
			t.Error("host principal asserted")
		}
		if r.URL.Path == "/redirect" {
			w.Header().Set("Location", "https://untrusted.invalid")
			w.WriteHeader(302)
			return
		}
		json.NewEncoder(w).Encode(map[string]any{"result": map[string]any{"published": true}})
	}))
	defer provider.Close()
	old := agentProductTransport
	agentProductTransport = provider.Client().Transport
	defer func() { agentProductTransport = old }()
	t.Setenv("EIGHTI_API_URL", provider.URL)
	id := identity{Token: "original-verified"}
	if _, e := agentProductCall(context.Background(), id, "POST", "/v1/presence/upsert", map[string]any{"sessionRef": "opaque-session"}); e != nil {
		t.Fatal(e)
	}
	if _, e := agentProductCall(context.Background(), id, "POST", "/redirect", nil); e == nil {
		t.Fatal("redirect accepted")
	}
	if calls != 2 {
		t.Fatal("unexpected retry")
	}
	t.Setenv("EIGHTI_API_URL", "")
	if _, e := agentProductCall(context.Background(), id, "POST", "/v1/presence/upsert", nil); e == nil {
		t.Fatal("missing endpoint accepted")
	}
	if calls != 2 {
		t.Fatal("fallback occurred")
	}
}
