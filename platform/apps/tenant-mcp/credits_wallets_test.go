package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestCreditsWalletsUseCallerToken(t *testing.T) {
	s := testServer(t)
	token := fixtureToken()
	goTrue := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"id": "user-1"})
	}))
	defer goTrue.Close()
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"tenantRef": "acme", "role": "viewer", "defaultNamespace": "acme"})
	}))
	defer control.Close()
	var requested bool
	identityREST := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.Header.Get("Authorization") != "Bearer "+token {
			t.Errorf("wallet RPC used unexpected path, method, or caller token")
			w.WriteHeader(http.StatusForbidden)
			return
		}
		switch r.URL.Path {

		case "/rpc/upsert_my_codex_session_agent", "/rpc/upsert_my_session_agent", "/rpc/record_my_agent_activity":
			writeJSON(w, http.StatusOK, map[string]any{"agent_ref": "codex-fixture"})
		default:
			t.Errorf("wallet RPC used unexpected path %q", r.URL.Path)
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer identityREST.Close()
	billing := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet || r.Header.Get("Authorization") != "Bearer "+token {
			t.Error("native Billing did not use caller token and GET")
			w.WriteHeader(403)
			return
		}
		switch r.URL.Path {
		case "/v1/credits/wallets":
			writeJSON(w, 200, map[string]any{"wallets": []map[string]any{{"id": "wallet-1", "ownerKind": "personal", "ownerRef": "user-1"}, {"id": "foreign-org", "ownerKind": "organization", "ownerRef": "elsewhere"}}})
		case "/v1/credit-ledger/wallets/wallet-1":
			requested = true
			writeJSON(w, 200, map[string]string{"id": "wallet-1", "owner_kind": "personal", "owner_ref": "user-1", "unit": "MODEL", "balance": "9223372036854775807"})
		default:
			t.Errorf("unexpected native path %s", r.URL.Path)
			w.WriteHeader(404)
		}
	}))
	defer billing.Close()
	t.Setenv("BIZIOPS_BILLING_API_URL", billing.URL)
	t.Setenv("SUPABASE_USER_URL", goTrue.URL)
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "claim-secret")
	t.Setenv("IDENTITY_REST_URL", identityREST.URL)
	req := httptest.NewRequest(http.MethodPost, "/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"tenant_credits_wallets_list","arguments":{}}}`))
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json, text/event-stream")
	response := httptest.NewRecorder()
	s.handler().ServeHTTP(response, req)
	if response.Code != http.StatusOK || !requested || !strings.Contains(response.Body.String(), `"balance":"9223372036854775807"`) {
		t.Fatalf("wallets were not returned through caller-scoped RPC: status=%d body=%s", response.Code, response.Body.String())
	}
}

func TestNativeWalletFailureIsClosed(t *testing.T) {
	provider := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(http.StatusBadGateway) }))
	defer provider.Close()
	t.Setenv("BIZIOPS_BILLING_API_URL", provider.URL)
	_, err := nativeCreditsWallets(context.Background(), identity{Subject: "user-1", Token: "caller", Tenant: "acme"})
	if err == nil || !strings.Contains(err.Error(), "HTTP 502") {
		t.Fatalf("provider outage did not fail closed: %v", err)
	}
	_, err = nativeCreditsWallets(context.Background(), identity{Subject: "service", Token: "service", Service: true})
	if err == nil || !strings.Contains(err.Error(), "authenticated user") {
		t.Fatal("service credential admitted")
	}
}
