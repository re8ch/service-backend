//go:build sessioncustody

package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
)

func TestStandaloneCustodyRoutes(t *testing.T) {
	actor := identity{Subject: "operator", Tenant: "admin", PlatformAdmin: true}
	h := custodyRoutes(&server{}, func(context.Context, string, string) (identity, error) { return actor, nil })
	request := func(path, token, body string) *httptest.ResponseRecorder {
		r := httptest.NewRequest("POST", path, strings.NewReader(body))
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("Accept", "application/json, text/event-stream")
		if token != "" {
			r.Header.Set("Authorization", "Bearer "+token)
		}
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		return w
	}
	for _, path := range []string{"/internal/managed-agent-session-custody", "/internal/managed-agent-event", "/internal/usage-events", "/credentials/redeem", "/tenant-plugin/mcp", "/billing/usage", "/oauth/token", "/v1/collaboration/resolve"} {
		if w := request(path, "example", ""); w.Code != 404 {
			t.Fatal(path, w.Code)
		}
	}
	if request("/internal/agent-session-custody", "", "").Code != 401 {
		t.Fatal("untrusted transport")
	}
	const list = `{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}`
	if request("/mcp", "", list).Code != 401 {
		t.Fatal("anonymous access")
	}
	w := request("/mcp", "sample-token", list)
	var response struct {
		Result struct{ Tools []struct{ Name string } }
	}
	if w.Code != http.StatusOK || json.Unmarshal(w.Body.Bytes(), &response) != nil || len(response.Result.Tools) != 1 || response.Result.Tools[0].Name != "platform_agent_session_bootstrap" || strings.Contains(w.Body.String(), "sample-token") {
		t.Fatal("invalid catalog", w.Code, w.Body.String())
	}
	actor.Tenant = "re8ch"
	if request("/mcp", "sample-token", list).Code != 403 {
		t.Fatal("wrong org")
	}
	actor.Tenant = "admin"
	actor.Service = true
	if request("/mcp", "sample-token", list).Code != 403 {
		t.Fatal("service impersonation")
	}
}

func TestStandaloneCustodyExcludesLegacyTargets(t *testing.T) {
	_, _, in, _, _ := custodyFixture(t)
	legacy := agentCustodyBoundary{Target: in.Target}
	if validLegacyExclusions(nil) || validLegacyExclusions([]agentCustodyBoundary{{}}) || validLegacyExclusions([]agentCustodyBoundary{legacy, legacy}) {
		t.Fatal("invalid exclusions accepted")
	}
	if !validLegacyExclusions([]agentCustodyBoundary{legacy}) {
		t.Fatal("valid exclusion refused")
	}
	if _, err := ordinaryCustodyTarget(context.Background(), in.Target, true); err != nil {
		t.Fatal(err)
	}
	if _, err := ordinaryCustodyTarget(independentEnrollment(context.Background()), in.Target, true); err == nil {
		t.Fatal("legacy target accepted by isolated worker")
	}
}

func TestStandaloneCustodyExpiryOwnership(t *testing.T) {
	const old = "11111111-1111-4111-8111-111111111111"
	const fresh = "22222222-2222-4222-8222-222222222222"
	item := func(uid string) any {
		return map[string]any{"metadata": map[string]any{"uid": uid}, "spec": map[string]any{"tenantRef": "re8ch", "serviceClass": "sandbox.runtime.v1"}}
	}
	items := []any{item(old), item(fresh), item(fresh)}
	ctx := independentEnrollment(context.Background())
	if len(ownedExpiryTargets(ctx, nil, items)) != 0 {
		t.Fatal("missing exclusions")
	}
	targets := ownedExpiryTargets(ctx, []agentCustodyBoundary{{Target: agentCustodyTarget{UID: old}}}, items)
	if len(targets) != 1 || targets[0].Target.UID != fresh {
		t.Fatal("overlapping expiry ownership")
	}
}

func TestStandaloneCustodyReceiptIsolation(t *testing.T) {
	legacy := context.Background()
	isolated := independentEnrollment(legacy)
	for _, ctx := range []context.Context{isolated, context.WithoutCancel(isolated)} {
		if receiptCollection(ctx) != "/api/v1/namespaces/re8ch-agent-receipts/configmaps" {
			t.Fatal("wrong receipt collection")
		}
	}
	if receiptCollection(legacy) != "/api/v1/namespaces/re8ch-default/configmaps" {
		t.Fatal("legacy collection changed")
	}
}

func TestStandaloneCustodyInventorySource(t *testing.T) {
	original := agentCustodyKube
	defer func() { agentCustodyKube = original }()
	const key = "AGENT_SESSION_CUSTODY_TARGETS"
	t.Setenv(key, "")
	value := `[{"target":{"runtimeUID":"11111111-2222-4333-8444-555555555555","userId":"11111111-2222-4333-8444-555555555556","expectedEmail":"agent@example.org","providerSandboxId":"cube-a"}}]`
	env := map[string]any{"name": key, "value": value}
	container := map[string]any{"name": "runtime", "env": []any{env}}
	agentCustodyKube = func(_ context.Context, method, path string, payload any) (map[string]any, error) {
		if method != "GET" || path != "/apis/apps/v1/namespaces/tenant-infrastructure/deployments/tenant-api" || payload != nil {
			t.Fatal("unexpected inventory operation")
		}
		pod := map[string]any{"containers": []any{container}}
		return map[string]any{"spec": map[string]any{"template": map[string]any{"spec": pod}}}, nil
	}
	if loadLegacyInventory(context.Background()) != nil || os.Getenv(key) != value {
		t.Fatal("inventory unavailable")
	}
	for _, bad := range []any{[]any{}, []any{env, env}, []any{map[string]any{"name": key, "value": "[]"}}} {
		container["env"] = bad
		if loadLegacyInventory(context.Background()) == nil {
			t.Fatal("unsafe exclusion source")
		}
	}
}
