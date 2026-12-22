package main

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/jackc/pgx/v5"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestOpenAPICatalogLiveProjection(t *testing.T) {
	dsn := os.Getenv("OPENAPI_CATALOG_TEST_DSN")
	if dsn == "" {
		t.Skip("requires disposable Catalog PostgreSQL fixture")
	}
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	writer, err := pgx.Connect(ctx, dsn)
	if err != nil {
		t.Fatal(err)
	}
	defer writer.Close(ctx)
	exec := func(sql string) {
		t.Helper()
		if _, err := writer.Exec(ctx, sql); err != nil {
			t.Fatal(err)
		}
	}
	exec("listen re8ch_mcp_catalog")
	db, err := openCatalogPostgreSQL(ctx, dsn+" user=billing_commerce_runtime")
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	id := identity{Subject: "operator", Tenant: "org_one", OrganizationRef: "org_one", Token: "private-login"}
	s := catalogFixture(t)
	s.catalogAuthority = db
	s.invocationIssuer = testInvocationIssuer(t)
	s.modules = &platformRegistry{entries: map[string]*platformModule{}}
	s.modulesOnce.Do(func() {})
	var calls atomic.Int32
	provider := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls.Add(1)
		raw, _ := io.ReadAll(r.Body)
		token := r.Header.Get("Authorization")
		if r.Method != "POST" || r.URL.RequestURI() != "/v1/check" || string(raw) != `{"value":"hello"}` || !strings.HasPrefix(token, "Bearer ey") || strings.Contains(token, id.Token) {
			t.Error("unexpected provider request")
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = io.WriteString(w, `{"ok":true}`)
	}))
	defer provider.Close()
	s.catalogHTTPTransport = registryRoundTripFunc(func(r *http.Request) (*http.Response, error) {
		if r.URL.Host != "demo.service.re8ch.com" || r.URL.Scheme != "https" {
			t.Error("wrong origin")
		}
		local := r.Clone(r.Context())
		local.URL.Host = provider.Listener.Addr().String()
		return provider.Client().Transport.RoundTrip(local)
	})
	ms := mcp.NewServer(&mcp.Implementation{Name: "test", Version: "1"}, nil)
	ms.AddReceivingMiddleware(func(next mcp.MethodHandler) mcp.MethodHandler {
		return func(c context.Context, m string, r mcp.Request) (mcp.Result, error) {
			return next(context.WithValue(c, identityKey{}, id), m, r)
		}
	})
	s.catalogServers = &activeMCPServers{entries: map[string]*activeMCPServer{"session": {server: ms, identity: id, requests: 1, plugin: true}}}
	left, right := mcp.NewInMemoryTransports()
	ss, err := ms.Connect(ctx, left, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer ss.Close()
	cs, err := mcp.NewClient(&mcp.Implementation{Name: "caller", Version: "1"}, nil).Connect(ctx, right, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer cs.Close()
	list := func(n int) {
		t.Helper()
		result, err := cs.ListTools(ctx, nil)
		if err != nil || len(result.Tools) != n {
			t.Fatal("list", n, err, result)
		}
	}
	signal := func() {
		t.Helper()
		n, err := writer.WaitForNotification(ctx)
		if err != nil || n.Payload != catalogTenantSignal(id.Tenant) || !s.refreshCatalogSignal(ctx, n.Payload) {
			t.Fatal("signal", err)
		}
	}
	const activate = `select commerce_api.mcp_catalog_action('org_one','22222222-2222-2222-2222-222222222222','activate','{"registrationRef":"mcpreg_44444444444444444444444444444444"}')`
	const disable = `select commerce_api.mcp_catalog_action('org_one','22222222-2222-2222-2222-222222222222','withdraw','{"registrationRef":"mcpreg_44444444444444444444444444444444","reason":"test"}')`
	list(0)
	if _, err := db.ExecContext(ctx, "update bifurcate.mcp_public_bindings set enabled=true"); err == nil {
		t.Fatal("runtime could change trusted binding")
	}
	if _, err := db.ExecContext(ctx, activate); err != nil {
		t.Fatal(err)
	}
	signal()
	list(1)
	if entries, err := s.openAPICatalog(ctx, "other"); err != nil || len(entries) > 0 {
		t.Fatal("wrong audience", err)
	}
	invoke := func(want bool) {
		t.Helper()
		result, err := cs.CallTool(ctx, &mcp.CallToolParams{Name: "oas_demo_check", Arguments: map[string]any{"value": "hello"}})
		if (err == nil && !result.IsError) != want {
			t.Fatal("call", result, err)
		}
	}
	entries, err := s.openAPICatalog(ctx, id.Tenant)
	if err != nil || len(entries) != 1 || strings.Join(entries[0].operation.Scopes, ",") != "demo.read" {
		t.Fatal("scope not narrowed", err)
	}
	result, err := cs.CallTool(ctx, &mcp.CallToolParams{Name: "oas_demo_check", Arguments: map[string]any{"value": 123}})
	if err == nil && !result.IsError {
		t.Fatal("invalid parameters accepted")
	}
	// Internal HTTP callers perform stateless JSON-RPC without initialize.
	rpc := func(body string) string {
		r := httptest.NewRequest("POST", "/internal/openapi/mcp", strings.NewReader(body))
		r.Header.Set("Content-Type", "application/json")
		r.Header.Set("Accept", "application/json, text/event-stream")
		r.Header.Set("Authorization", "Bearer "+id.Token)
		w := httptest.NewRecorder()
		s.serveCatalogOperations(w, r, id)
		if w.Code != 200 {
			t.Fatal(w.Code, w.Body.String())
		}
		return w.Body.String()
	}
	const discover = `{"jsonrpc":"2.0","id":1,"method":"tools/list"}`
	if got := rpc(discover); !strings.Contains(got, "oas_demo_check") || strings.Count(got, `"name":`) != 1 {
		t.Fatal(got)
	}
	if got := rpc(`{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"oas_demo_check","arguments":{"value":"hello"}}}`); !strings.Contains(got, "ok") {
		t.Fatal(got)
	}
	invoke(true)
	if _, err := db.ExecContext(ctx, disable); err != nil {
		t.Fatal(err)
	}
	invoke(false)
	signal()
	list(0)
	if got := rpc(discover); strings.Contains(got, "oas_demo_check") {
		t.Fatal(got)
	}
	if calls.Load() != 2 {
		t.Fatal("wrong provider call count", calls.Load())
	}
}
