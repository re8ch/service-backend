package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestAgentDirectoryListUsesActiveOrganizationAndSafeProjection(t *testing.T) {
	var directoryCalled bool
	var pruneCalled bool
	authority := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer user-token" {
			t.Fatalf("authorization=%q", r.Header.Get("Authorization"))
		}
		switch r.URL.Path {
		case "/rpc/my_tenant_runtime_contexts":
			writeJSON(w, 200, []map[string]any{{"tenant_ref": "acme", "is_active": true}})
		case "/v1/agents":
			directoryCalled = true
			writeJSON(w, 200, map[string]any{"result": map[string]any{"organizationRef": "acme", "agents": []map[string]any{{
				"agentRef": "acme-agent", "displayName": "Acme Agent", "roleTitle": "Reviewer",
				"state": "working", "activityCategory": "review", "statusStartedAt": "2026-12-02T00:00:00Z",
				"heartbeatAt": "2026-12-02T00:00:30Z", "public_work_url": "https://github.com/re8ch/service-backend/pull/1",
			}}}})
		case "/rpc/prune_expired_codex_session_agents":
			pruneCalled = true
			writeJSON(w, 200, 0)
		default:
			http.NotFound(w, r)
		}
	}))
	defer authority.Close()
	t.Setenv("EIGHTI_API_URL", authority.URL)
	oldTransport := agentProductTransport
	agentProductTransport = authority.Client().Transport
	defer func() { agentProductTransport = oldTransport }()

	ms := mcp.NewServer(&mcp.Implementation{Name: "test", Version: "1"}, nil)
	caller := identity{Subject: "user-1", Token: "user-token", Tenant: "acme", OrganizationRef: "acme"}
	ms.AddReceivingMiddleware(func(next mcp.MethodHandler) mcp.MethodHandler {
		return func(ctx context.Context, method string, request mcp.Request) (mcp.Result, error) {
			return next(context.WithValue(ctx, identityKey{}, caller), method, request)
		}
	})
	(&server{}).registerAgentDirectoryTools(ms)
	ctx := context.Background()
	left, right := mcp.NewInMemoryTransports()
	serverSession, err := ms.Connect(ctx, left, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer serverSession.Close()
	client := mcp.NewClient(&mcp.Implementation{Name: "test-client", Version: "1"}, nil)
	clientSession, err := client.Connect(ctx, right, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer clientSession.Close()
	result, err := clientSession.CallTool(ctx, &mcp.CallToolParams{Name: "agent_directory_list", Arguments: map[string]any{}})
	if err != nil {
		t.Fatal(err)
	}
	if !directoryCalled || pruneCalled {
		t.Fatalf("directory=%v prune=%v", directoryCalled, pruneCalled)
	}
	encoded, _ := json.Marshal(result)
	for _, expected := range []string{`"organizationRef":"acme"`, `"agentRef":"acme-agent"`, `"activityCategory":"review"`} {
		if !strings.Contains(string(encoded), expected) {
			t.Fatalf("result %s missing %s", encoded, expected)
		}
	}
	if strings.Contains(string(encoded), "private") || strings.Contains(string(encoded), "mailbox") {
		t.Fatalf("private fields leaked: %s", encoded)
	}
}
