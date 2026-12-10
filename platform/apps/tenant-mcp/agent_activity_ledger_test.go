package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestClaudeSessionKeepsDescribedNameAndRecordsActivity(t *testing.T) {
	var mu sync.Mutex
	var upserts, activities []map[string]any
	authority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer r.Body.Close()
		var payload map[string]any
		_ = json.NewDecoder(r.Body).Decode(&payload)
		mu.Lock()
		defer mu.Unlock()
		switch r.URL.Path {
		case "/rpc/upsert_my_session_agent":
			upserts = append(upserts, payload)
			response := map[string]any{"agent_ref": "codex-fixture", "work_ref": payload["p_work_ref"]}
			if payload["p_parent_session_ref"] != nil {
				response["agent_ref"], response["parent_agent_ref"] = "codex-child", "codex-fixture"
			}
			writeJSON(w, 200, response)
		case "/rpc/record_my_agent_activity":
			activities = append(activities, payload)
			writeJSON(w, 200, map[string]any{"event_id": "aae_fixture", "attempt_seq": 1})
		default:
			http.NotFound(w, r)
		}
	}))
	defer authority.Close()
	t.Setenv("IDENTITY_REST_URL", authority.URL)
	t.Setenv("IDENTITY_REST_RW_URL", authority.URL)

	ms := mcp.NewServer(&mcp.Implementation{Name: "activity-fixture", Version: "1"}, nil)
	ms.AddReceivingMiddleware(verifiedMCPSessionIdentity, agentPresenceObserver)
	mcp.AddTool(ms, &mcp.Tool{Name: "grafana_query_loki_logs"}, func(context.Context, *mcp.CallToolRequest, struct {
		Query string `json:"query"`
	}) (*mcp.CallToolResult, any, error) {
		return &mcp.CallToolResult{IsError: true, Content: []mcp.Content{&mcp.TextContent{Text: "private upstream detail"}}}, nil, nil
	})
	(&server{}).registerAgentDirectoryTools(ms)
	transport := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{JSONResponse: true, SessionTimeout: time.Minute})
	endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		id := identity{Subject: "user-a", Token: "user-token", Tenant: "acme", OrganizationRef: "acme"}
		withVerifiedMCPSession(transport).ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
	}))
	defer endpoint.Close()

	client := mcp.NewClient(&mcp.Implementation{Name: "claude-ai", Version: "0.1.0"}, nil)
	session, err := client.Connect(context.Background(), &mcp.StreamableClientTransport{
		Endpoint: endpoint.URL + "/mcp", HTTPClient: &http.Client{Transport: authenticatedMCPTransport{base: http.DefaultTransport, token: "user-token"}},
		DisableStandaloneSSE: true, MaxRetries: -1,
	}, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer session.Close()
	call := func(name string, args map[string]any) *mcp.CallToolResult {
		t.Helper()
		result, err := session.CallTool(context.Background(), &mcp.CallToolParams{Name: name, Arguments: args})
		if err != nil {
			t.Fatal(err)
		}
		return result
	}
	described := call("agent_session_describe", map[string]any{
		"displayName": "Claude · plugin thread", "activityCategory": "implementation",
		"workRef": "github:pr:8iops/re8ch-plugin#3",
	})
	if encoded, _ := json.Marshal(described.StructuredContent); !strings.Contains(string(encoded), `"workRef":"github:pr:8iops/re8ch-plugin#3"`) {
		t.Fatalf("describe output=%s", encoded)
	}
	call("grafana_query_loki_logs", map[string]any{"query": "secret-looking prompt text"})
	sub := call("agent_session_describe", map[string]any{
		"displayName": "Reviewer", "activityCategory": "review", "subagentLabel": "reviewer-1",
	})
	if encoded, _ := json.Marshal(sub.StructuredContent); !strings.Contains(string(encoded), `"parentAgentRef":"codex-fixture"`) {
		t.Fatalf("subagent output=%s", encoded)
	}
	if bad := call("agent_session_describe", map[string]any{"displayName": "x", "activityCategory": "review", "subagentLabel": "Bad Label"}); !bad.IsError {
		t.Fatal("invalid subagent label was accepted")
	}

	deadline := time.Now().Add(3 * time.Second)
	for {
		mu.Lock()
		n := len(activities)
		mu.Unlock()
		if n >= 4 || time.Now().After(deadline) {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	mu.Lock()
	defer mu.Unlock()
	var automatic map[string]any
	for _, upsert := range upserts {
		if upsert["p_harness"] != "claude" {
			t.Fatalf("harness not detected: %v", upsert)
		}
		if upsert["p_activity_category"] == "research" {
			automatic = upsert
		}
	}
	if automatic == nil || automatic["p_display_name"] != nil || automatic["p_work_ref"] != nil {
		t.Fatalf("automatic heartbeat must not overwrite described name or work: %v", upserts)
	}
	var child map[string]any
	for _, upsert := range upserts {
		if upsert["p_parent_session_ref"] != nil {
			child = upsert
		}
	}
	if child == nil || !strings.HasPrefix(child["p_session_ref"].(string), "sub:") || child["p_parent_session_ref"] != automatic["p_session_ref"] {
		t.Fatalf("subagent payload=%v", child)
	}
	var toolEvent map[string]any
	for _, activity := range activities {
		if activity["p_tool_name"] == "grafana_query_loki_logs" {
			toolEvent = activity
		}
	}
	if toolEvent == nil || toolEvent["p_outcome"] != "tool_error" || toolEvent["p_error_class"] != "tool" || toolEvent["p_client_version"] != "0.1.0" || toolEvent["p_kind"] != "tool_call" {
		t.Fatalf("activity event=%v (all=%v)", toolEvent, activities)
	}
	if encoded, _ := json.Marshal(activities); strings.Contains(string(encoded), "secret-looking") || strings.Contains(string(encoded), "private upstream") {
		t.Fatalf("tool content leaked into the activity ledger: %s", encoded)
	}
}
