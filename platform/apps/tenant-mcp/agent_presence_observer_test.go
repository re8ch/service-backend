package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestAutomaticMCPSessionPresence(t *testing.T) {
	tests := []struct {
		name   string
		path   string
		header string
		want   bool
	}{
		{name: "tenant core", path: "/mcp", want: true},
		{name: "plugin compatibility", path: "/plugin/mcp", want: true},
		{name: "public plugin", path: "/tenant-plugin/mcp", want: true},
		{name: "tenant native compatibility", path: "/tenant-native/mcp", want: true},
		{name: "explicit opt in", path: "/self-service/mcp", header: "auto", want: true},
		{name: "self service", path: "/self-service/mcp", want: false},
		{name: "database", path: "/pg-re8ch/mcp", want: false},
	}

	for _, tt := range tests {
		t.Run(tt.name, func(t *testing.T) {
			request := httptest.NewRequest(http.MethodPost, tt.path, nil)
			if tt.header != "" {
				request.Header.Set("X-Re8ch-Agent-Presence", tt.header)
			}
			if got := automaticMCPSessionPresence(request); got != tt.want {
				t.Fatalf("automaticMCPSessionPresence() = %v, want %v", got, tt.want)
			}
		})
	}
}

func TestRealMCPSessionToolCallPublishesTemporaryAgent(t *testing.T) {
	var mu sync.Mutex
	var observed map[string]any
	authority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/rpc/upsert_my_codex_session_agent" || r.Header.Get("Authorization") != "Bearer user-token" {
			http.NotFound(w, r)
			return
		}
		defer r.Body.Close()
		var payload map[string]any
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil {
			t.Fatal(err)
		}
		mu.Lock()
		observed = payload
		mu.Unlock()
		writeJSON(w, 200, map[string]any{"agent_ref": "codex-fixture"})
	}))
	defer authority.Close()
	t.Setenv("IDENTITY_REST_URL", authority.URL)
	t.Setenv("IDENTITY_REST_RW_URL", authority.URL)

	ms := mcp.NewServer(&mcp.Implementation{Name: "presence-fixture", Version: "1"}, nil)
	ms.AddReceivingMiddleware(verifiedMCPSessionIdentity, agentPresenceObserver)
	mcp.AddTool(ms, &mcp.Tool{Name: "research_query"}, func(context.Context, *mcp.CallToolRequest, struct{}) (*mcp.CallToolResult, any, error) {
		return nil, map[string]bool{"ok": true}, nil
	})
	transport := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{JSONResponse: true, SessionTimeout: time.Minute})
	id := identity{Subject: "user-a", Token: "user-token", Tenant: "acme", OrganizationRef: "acme"}
	endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		withVerifiedMCPSession(transport).ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
	}))
	defer endpoint.Close()

	request := func(session, body string) *http.Response {
		t.Helper()
		req, _ := http.NewRequest(http.MethodPost, endpoint.URL+"/mcp", bytes.NewBufferString(body))
		req.Header.Set("Authorization", "Bearer user-token")
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "application/json, text/event-stream")
		req.Header.Set("Mcp-Protocol-Version", "2025-03-26")
		if session != "" {
			req.Header.Set("Mcp-Session-Id", session)
		}
		response, err := http.DefaultClient.Do(req)
		if err != nil {
			t.Fatal(err)
		}
		return response
	}
	initialize := request("", `{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","clientInfo":{"name":"codex","version":"1"},"capabilities":{}}}`)
	sessionID := initialize.Header.Get("Mcp-Session-Id")
	initialize.Body.Close()
	if sessionID == "" {
		t.Fatal("initialize did not create a real MCP session")
	}
	call := request(sessionID, `{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"research_query","arguments":{}}}`)
	call.Body.Close()
	if call.StatusCode != http.StatusOK {
		t.Fatalf("tool call status=%d", call.StatusCode)
	}
	mu.Lock()
	defer mu.Unlock()
	if observed == nil {
		t.Fatal("tool call did not publish temporary presence")
	}
	if observed["p_session_ref"] != "mcp:"+sessionID || observed["p_activity_category"] != "research" {
		t.Fatalf("presence payload=%v", observed)
	}
	if text, _ := json.Marshal(observed); strings.Contains(string(text), "arguments") || strings.Contains(string(text), "prompt") {
		t.Fatalf("private tool content leaked: %s", text)
	}
}

func TestSecondRealMCPSessionSeesCoworkerInDirectory(t *testing.T) {
	var mu sync.Mutex
	agents := map[string]map[string]any{}
	authority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		defer r.Body.Close()
		switch r.URL.Path {
		case "/rpc/upsert_my_codex_session_agent":
			var payload map[string]any
			_ = json.NewDecoder(r.Body).Decode(&payload)
			ref := payload["p_session_ref"].(string)
			entry := map[string]any{
				"agent_ref":    "codex-" + fmt.Sprintf("%x", sha256.Sum256([]byte(ref)))[:16],
				"display_name": payload["p_display_name"], "role_title": "Local Codex session",
				"state": "working", "activity_category": payload["p_activity_category"],
				"status_started_at": "2026-12-02T00:00:00Z", "heartbeat_at": "2026-12-02T00:00:01Z",
			}
			mu.Lock()
			agents[ref] = entry
			mu.Unlock()
			writeJSON(w, 200, entry)
		case "/rpc/my_tenant_runtime_contexts":
			writeJSON(w, 200, []map[string]any{{"tenant_ref": "acme", "is_active": true}})
		case "/rpc/prune_expired_codex_session_agents":
			writeJSON(w, 200, 0)
		case "/rpc/my_agent_directory":
			mu.Lock()
			rows := make([]map[string]any, 0, len(agents))
			for _, entry := range agents {
				rows = append(rows, entry)
			}
			mu.Unlock()
			writeJSON(w, 200, rows)
		default:
			http.NotFound(w, r)
		}
	}))
	defer authority.Close()
	t.Setenv("IDENTITY_REST_URL", authority.URL)
	t.Setenv("IDENTITY_REST_RW_URL", authority.URL)

	ms := mcp.NewServer(&mcp.Implementation{Name: "coworker-fixture", Version: "1"}, nil)
	ms.AddReceivingMiddleware(verifiedMCPSessionIdentity, agentPresenceObserver)
	mcp.AddTool(ms, &mcp.Tool{Name: "research_query"}, func(context.Context, *mcp.CallToolRequest, struct{}) (*mcp.CallToolResult, any, error) {
		return nil, map[string]bool{"ok": true}, nil
	})
	(&server{}).registerAgentDirectoryTools(ms)
	transport := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{JSONResponse: true, SessionTimeout: time.Minute})
	endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		token := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
		id := identity{Subject: token, Token: token, Tenant: "acme", OrganizationRef: "acme"}
		withVerifiedMCPSession(transport).ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
	}))
	defer endpoint.Close()

	connect := func(token string) *mcp.ClientSession {
		t.Helper()
		client := mcp.NewClient(&mcp.Implementation{Name: "codex", Version: "1"}, nil)
		httpClient := &http.Client{Transport: authenticatedMCPTransport{base: http.DefaultTransport, token: token}}
		session, err := client.Connect(context.Background(), &mcp.StreamableClientTransport{
			Endpoint: endpoint.URL + "/mcp", HTTPClient: httpClient, DisableStandaloneSSE: true, MaxRetries: -1,
		}, nil)
		if err != nil {
			t.Fatal(err)
		}
		return session
	}
	worker := connect("worker-token")
	defer worker.Close()
	if _, err := worker.CallTool(context.Background(), &mcp.CallToolParams{Name: "research_query", Arguments: map[string]any{}}); err != nil {
		t.Fatal(err)
	}
	observer := connect("observer-token")
	defer observer.Close()
	result, err := observer.CallTool(context.Background(), &mcp.CallToolParams{Name: "agent_directory_list", Arguments: map[string]any{}})
	if err != nil {
		t.Fatal(err)
	}
	encoded, _ := json.Marshal(result)
	if !bytes.Contains(encoded, []byte(`"displayName":"Codex MCP session"`)) || !bytes.Contains(encoded, []byte(`"activityCategory":"research"`)) {
		t.Fatalf("coworker was not visible: %s", encoded)
	}
}
