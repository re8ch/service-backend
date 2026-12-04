package main

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"sort"
	"strings"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// Requires a disposable, migrated database. Never point this at a shared database.
func TestCatalogPostgresCommitToExistingSession(t *testing.T) {
	dsn := os.Getenv("CATALOG_NOTIFICATION_TEST_DSN")
	if dsn == "" {
		t.Skip("disposable PostgreSQL integration")
	}
	raw, err := os.ReadFile(os.Getenv("CATALOG_NOTIFICATION_TEST_FIXTURE"))
	if err != nil {
		t.Fatal(err)
	}
	var fixture map[string]string
	if err = json.Unmarshal(raw, &fixture); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	defer cancel()
	db, err := openCatalogPostgreSQL(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	exec := func(query string) {
		t.Helper()
		if _, err := db.ExecContext(ctx, query); err != nil {
			t.Fatal(err)
		}
	}
	upstream := mcp.NewServer(&mcp.Implementation{Name: "local-pg-upstream", Version: "1"}, nil)
	mcp.AddTool(upstream, &mcp.Tool{Name: "list_tables", InputSchema: map[string]any{"type": "object"}}, func(context.Context, *mcp.CallToolRequest, map[string]any) (*mcp.CallToolResult, any, error) {
		return nil, map[string]any{"result": "actual-tls-invocation"}, nil
	})
	backend := httptest.NewTLSServer(mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return upstream }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true}))
	defer backend.Close()
	endpoint := backend.URL + "/mcp"
	previous := http.DefaultTransport
	http.DefaultTransport = backend.Client().Transport
	defer func() { http.DefaultTransport = previous }()
	id := identity{Tenant: "org_one", Subject: "existing-user"}
	type replica struct {
		s       *server
		client  *mcp.ClientSession
		changed chan struct{}
	}
	replicas := make([]replica, 2)
	for i := range replicas {
		s := catalogFixture(t)
		s.catalogAuthority = db
		s.modules = &platformRegistry{entries: map[string]*platformModule{"supabase": {backend: platformBackend{URL: endpoint, AuthMode: "none"}}}}
		s.modulesOnce.Do(func() {})
		ms := mcp.NewServer(&mcp.Implementation{Name: "old-session", Version: "1"}, &mcp.ServerOptions{Capabilities: &mcp.ServerCapabilities{Tools: &mcp.ToolCapabilities{ListChanged: true}}})
		ms.AddReceivingMiddleware(func(next mcp.MethodHandler) mcp.MethodHandler {
			return func(c context.Context, method string, r mcp.Request) (mcp.Result, error) {
				return next(context.WithValue(c, identityKey{}, id), method, r)
			}
		})
		s.catalogServers = &activeMCPServers{entries: map[string]*activeMCPServer{"existing": {server: ms, identity: id, requests: 1}}}
		left, right := mcp.NewInMemoryTransports()
		ss, err := ms.Connect(ctx, left, nil)
		if err != nil {
			t.Fatal(err)
		}
		defer ss.Close()
		changed := make(chan struct{}, 64)
		client := mcp.NewClient(&mcp.Implementation{Name: "pre-publication", Version: "1"}, &mcp.ClientOptions{ToolListChangedHandler: func(context.Context, *mcp.ToolListChangedRequest) { changed <- struct{}{} }})
		cs, err := client.Connect(ctx, right, nil)
		if err != nil {
			t.Fatal(err)
		}
		defer cs.Close()
		listener, err := s.openCatalogNotifications(ctx)
		if err != nil {
			t.Fatal(err)
		}
		watch, stop := context.WithCancel(ctx)
		done := make(chan struct{})
		go func() { defer close(done); s.consumeCatalogNotifications(watch, listener) }()
		defer func() { stop(); <-done; listener.Close(context.Background()) }()
		replicas[i] = replica{s, cs, changed}
	}
	var timings []time.Duration
	for n := 1; n <= 20; n++ {
		revision := fmt.Sprintf("mcprev_%032x", n+100)
		registration := fmt.Sprintf("mcpreg_%032x", n+100)
		submission := strings.ReplaceAll(fixture["submission"], fixture["REVISION"], revision)
		submission = strings.ReplaceAll(submission, "'revisionNumber',1", fmt.Sprintf("'revisionNumber',%d", n))
		submission = strings.ReplaceAll(submission, "https://mcp.supabase.com/mcp", endpoint)
		exec(fmt.Sprintf("select * from bifurcate_api.submit_mcp_server_revision('org_one','%s',%s)", fixture["REQUESTOR"], submission))
		exec(fmt.Sprintf("select * from bifurcate_api.request_mcp_catalog_registration('%s','org_one','%s','%s','%s','create-catalog-%d','%s','oauthcl_abcdefghijklmnop')", registration, fixture["SERVER"], revision, fixture["REQUESTOR"], n, fixture["DIGEST"]))
		for _, step := range [][3]string{{"requested", "validated", fixture["REQUESTOR"]}, {"validated", "approved", fixture["REVIEWER"]}, {"approved", "published", fixture["REVIEWER"]}} {
			exec(fmt.Sprintf("select * from bifurcate_api.transition_mcp_catalog_registration('%s','%s','%s','%s',null)", registration, step[0], step[1], step[2]))
		}
		previousRevision := "null"
		if n > 1 {
			previousRevision = fmt.Sprintf("'mcprev_%032x'", n+99)
		}
		started := time.Now()
		exec(fmt.Sprintf("select * from bifurcate_api.activate_mcp_catalog_revision('%s','%s',%s)", registration, fixture["REVIEWER"], previousRevision))
		for _, r := range replicas {
			for {
				listed, err := r.client.ListTools(ctx, nil)
				if err != nil {
					t.Fatal(err)
				}
				if len(listed.Tools) == 1 && listed.Tools[0].Meta["re8ch.com/catalog"].(map[string]any)["revision"] == revision {
					break
				}
				select {
				case <-r.changed:
				case <-ctx.Done():
					t.Fatal(ctx.Err())
				}
			}
			called, err := r.client.CallTool(ctx, &mcp.CallToolParams{Name: "supabase_list_tables", Arguments: map[string]any{}})
			if err != nil || called.IsError {
				t.Fatalf("real upstream call failed: %v %v", called, err)
			}
			payload, err := json.Marshal(called)
			if err != nil || !strings.Contains(string(payload), "actual-tls-invocation") {
				t.Fatalf("missing upstream result: %s %v", payload, err)
			}
		}
		timings = append(timings, time.Since(started))
		if n == 20 {
			entries, err := replicas[0].s.authoritativeCatalog(ctx, id.Tenant)
			if err != nil {
				t.Fatal(err)
			}
			cached := entries[0]
			other := identity{Tenant: "other", Subject: id.Subject}
			if err := replicas[0].s.validateProjectedCall(context.WithValue(ctx, identityKey{}, other), id, cached, cached.Definition.Tools[0]); err == nil {
				t.Fatal("cross-tenant cached invocation accepted")
			}
			exec(fmt.Sprintf("select * from bifurcate_api.transition_mcp_catalog_registration('%s','published','revoked','%s','local regression')", registration, fixture["REVIEWER"]))
			// Authority denies immediately, even before the removal reaches old consumers.
			if err := replicas[0].s.validateProjectedCall(context.WithValue(ctx, identityKey{}, id), id, cached, cached.Definition.Tools[0]); err == nil {
				t.Fatal("revoked cached invocation accepted")
			}
			for _, r := range replicas {
				for {
					listed, err := r.client.ListTools(ctx, nil)
					if err != nil {
						t.Fatal(err)
					}
					if len(listed.Tools) == 0 {
						break
					}
					select {
					case <-r.changed:
					case <-ctx.Done():
						t.Fatal(ctx.Err())
					}
				}
				called, err := r.client.CallTool(ctx, &mcp.CallToolParams{Name: "supabase_list_tables", Arguments: map[string]any{}})
				if err == nil && !called.IsError {
					t.Fatal("revoked tool invoked")
				}
			}
		}
	}
	sort.Slice(timings, func(i, j int) bool { return timings[i] < timings[j] })
	t.Logf("LOCAL commit-to-call on TWO pre-existing sessions (20 revisions): p50=%s p95=%s", timings[9], timings[18])
}
