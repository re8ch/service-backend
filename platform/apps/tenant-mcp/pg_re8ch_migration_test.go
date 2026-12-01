package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"sync/atomic"
	"testing"

	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestTenantRuntimeBootstrapWithoutLedgerIsExact(t *testing.T) {
	missing := &pgconn.PgError{Code: "42P01", Message: `relation "admin_database_operations" does not exist`}
	if !tenantRuntimeBootstrapWithoutLedger(tenantRuntimeBootstrapName, tenantRuntimeBootstrapSHA256, missing) {
		t.Fatal("reviewed tenant runtime bootstrap did not accept its missing ledger")
	}
	for _, test := range []struct {
		name   string
		digest any
		err    error
	}{
		{"other_migration", tenantRuntimeBootstrapSHA256, missing},
		{tenantRuntimeBootstrapName, "different", missing},
		{tenantRuntimeBootstrapName, tenantRuntimeBootstrapSHA256, &pgconn.PgError{Code: "42501"}},
		{tenantRuntimeBootstrapName, tenantRuntimeBootstrapSHA256, errors.New("missing")},
	} {
		if tenantRuntimeBootstrapWithoutLedger(test.name, test.digest, test.err) {
			t.Fatalf("unreviewed bootstrap was accepted: %#v", test)
		}
	}
}

func TestPgRe8chMigrationPlanHashesReviewedBytesExactly(t *testing.T) {
	query := "SELECT 1;\n"
	plan, _, err := pgRe8chMigrationPlan("reviewed_migration", query)
	if err != nil {
		t.Fatal(err)
	}
	if plan["sqlSha256"] != "b4e0497804e46e0a0b0b8c31975b062152d551bac49c3c2e80932567b4085dcd" {
		t.Fatalf("migration plan changed reviewed bytes: %#v", plan)
	}
}

func TestPgRe8chMCPRemainsStatelessAcrossReplicas(t *testing.T) {
	newReplica := func(name string) http.Handler {
		server := mcp.NewServer(&mcp.Implementation{Name: name, Version: "1"}, nil)
		mcp.AddTool(server, &mcp.Tool{Name: "pg_re8ch_list_tables"},
			func(context.Context, *mcp.CallToolRequest, map[string]any) (*mcp.CallToolResult, any, error) {
				return nil, map[string]any{"tables": []any{}}, nil
			})
		return mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return server },
			&mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true})
	}

	request := func(replica http.Handler, method string, id int, session string) *httptest.ResponseRecorder {
		body, err := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": id, "method": method, "params": map[string]any{}})
		if err != nil {
			t.Fatal(err)
		}
		req := httptest.NewRequest(http.MethodPost, "/pg-re8ch/mcp", bytes.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "application/json, text/event-stream")
		if session != "" {
			req.Header.Set("Mcp-Session-Id", session)
		}
		ctx := context.WithValue(req.Context(), pgRe8chPublicationKey{}, true)
		if method == "initialize" {
			ctx = context.WithValue(ctx, mcpInitializeKey{}, true)
		}
		req = req.WithContext(ctx)
		response := httptest.NewRecorder()
		mcpRequestHandler(req, replica, http.NotFoundHandler(), http.NotFoundHandler()).ServeHTTP(response, req)
		return response
	}

	first := request(newReplica("pg-re8ch-a"), "initialize", 1, "")
	if first.Code != http.StatusOK || first.Header().Get("Mcp-Session-Id") != "" {
		t.Fatalf("PG initialize created an in-memory session: status=%d session=%q body=%s", first.Code, first.Header().Get("Mcp-Session-Id"), first.Body.String())
	}
	second := request(newReplica("pg-re8ch-b"), "tools/list", 2, "session-from-another-replica")
	if second.Code != http.StatusOK || !bytes.Contains(second.Body.Bytes(), []byte("pg_re8ch_list_tables")) {
		t.Fatalf("PG tools/list depended on replica-local session state: status=%d body=%s", second.Code, second.Body.String())
	}
}

func TestMCPRequestHandlerPreservesStatefulTenantSessions(t *testing.T) {
	marker := func(status int) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(status) })
	}
	stateless := marker(http.StatusNoContent)
	modern := marker(http.StatusAccepted)
	stateful := marker(http.StatusCreated)
	for name, req := range map[string]*http.Request{
		"initialize": httptest.NewRequest(http.MethodPost, "/mcp", nil).WithContext(context.WithValue(context.Background(), mcpInitializeKey{}, true)),
		"session":    httptest.NewRequest(http.MethodPost, "/plugin/mcp", nil),
		"stream":     httptest.NewRequest(http.MethodGet, "/mcp", nil),
	} {
		if name == "session" {
			req.Header.Set("Mcp-Session-Id", "tenant-session")
		}
		response := httptest.NewRecorder()
		mcpRequestHandler(req, stateless, modern, stateful).ServeHTTP(response, req)
		if response.Code != http.StatusCreated {
			t.Errorf("%s no longer uses the stateful tenant handler: status=%d", name, response.Code)
		}
	}
}

func TestPgRe8chMigrationFacadeBindsPlanAdminAndIdempotency(t *testing.T) {
	var previewCalls atomic.Int32
	var applyCalls atomic.Int32
	upstreamServer := mcp.NewServer(&mcp.Implementation{Name: "supabase-studio", Version: "1"}, nil)
	mcp.AddTool(upstreamServer, &mcp.Tool{Name: "apply_migration", InputSchema: map[string]any{
		"type": "object", "additionalProperties": false,
		"properties": map[string]any{
			"name":  map[string]any{"type": "string"},
			"query": map[string]any{"type": "string"},
		},
		"required": []any{"name", "query"},
	}},
		func(_ context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			t.Fatalf("migration escaped the bounded re8ch_billing writer: %#v", input)
			return nil, nil, nil
		})
	mcp.AddTool(upstreamServer, &mcp.Tool{Name: "execute_sql", InputSchema: map[string]any{
		"type": "object", "additionalProperties": false,
		"properties": map[string]any{"query": map[string]any{"type": "string"}}, "required": []any{"query"},
	}}, func(_ context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
		if _, ok := input["project_id"]; ok || input["query"] != "SELECT * FROM tenant_runtime.tool_registrations" {
			t.Fatalf("execute_sql arguments changed: %#v", input)
		}
		return nil, map[string]any{"query": input["query"]}, nil
	})
	mcp.AddTool(upstreamServer, &mcp.Tool{Name: "list_migrations"},
		func(context.Context, *mcp.CallToolRequest, map[string]any) (*mcp.CallToolResult, any, error) {
			return nil, map[string]any{"migrations": []any{}}, nil
		})
	mcp.AddTool(upstreamServer, &mcp.Tool{Name: "list_tables", InputSchema: map[string]any{
		"type": "object", "additionalProperties": false, "properties": map[string]any{
			"schemas": map[string]any{"type": "array", "items": map[string]any{"type": "string"}},
			"verbose": map[string]any{"type": "boolean"},
		},
	}}, func(_ context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
		if _, ok := input["project_id"]; ok || input["verbose"] != false {
			t.Fatalf("list_tables arguments changed: %#v", input)
		}
		schemas, ok := input["schemas"].([]any)
		if !ok || len(schemas) != 2 || schemas[0] != "tenant_runtime" || schemas[1] != "public" {
			t.Fatalf("list_tables schemas changed: %#v", input)
		}
		return nil, map[string]any{"tables": []any{}}, nil
	})
	upstreamHandler := mcp.NewStreamableHTTPHandler(
		func(*http.Request) *mcp.Server { return upstreamServer },
		&mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true},
	)
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		body, err := io.ReadAll(r.Body)
		if err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		r.Body = io.NopCloser(bytes.NewReader(body))
		if bytes.Contains(body, []byte(`"method":"tools/list"`)) {
			time.Sleep(1100 * time.Millisecond)
		}
		upstreamHandler.ServeHTTP(w, r)
	}))
	defer upstream.Close()
	adminServer := mcp.NewServer(&mcp.Implementation{Name: "ops-admin", Version: "1"}, nil)
	mcp.AddTool(adminServer, &mcp.Tool{Name: "postgres_admin_sql"},
		func(_ context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			if input["database"] != pgRe8chRuntimeDatabase || input["readOnly"] != false ||
				input["transactional"] != false || input["sql"] != "CREATE TABLE tenant_runtime.test(id bigint);" ||
				input["approvalId"] != "re8ch/service-backend#3469" || input["idempotencyKey"] != "issue-3469-tenant-runtime-v1" {
				t.Fatalf("unsafe Admin SQL arguments: %#v", input)
			}
			if input["inventoryHash"] == "" {
				t.Fatal("migration did not bind the current database governance inventory")
			}
			if input["apply"] != true {
				previewCalls.Add(1)
				return &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: `{"status":"planned","database":"re8ch_billing","planHash":"backend-plan"}`}}}, nil, nil
			}
			if input["planHash"] != "backend-plan" {
				t.Fatalf("apply did not bind the backend preview: %#v", input)
			}
			applyCalls.Add(1)
			return &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: `{"status":"executed","database":"re8ch_billing"}`}}}, nil, nil
		})
	adminUpstream := httptest.NewServer(mcp.NewStreamableHTTPHandler(
		func(*http.Request) *mcp.Server { return adminServer },
		&mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true},
	))
	defer adminUpstream.Close()

	registry := filepath.Join(t.TempDir(), "modules.json")
	writeRegistry(t, registry, map[string]platformBackend{
		"pg_re8ch":  {URL: upstream.URL, AuthMode: "none"},
		"ops_admin": {URL: adminUpstream.URL, AuthMode: "none"},
	})
	t.Setenv("PLATFORM_MODULE_REGISTRY", registry)
	s := &server{}
	var err error
	s.ledger, err = openLedger(filepath.Join(t.TempDir(), "ledger.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer s.ledger.Close()
	defer func() {
		if s.modules != nil {
			s.modules.close()
		}
	}()

	mcpHandler := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return s.pgRe8chAdminMCP() },
		&mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true})
	adminIdentity := identity{Subject: "admin-user", Tenant: "admin", OrganizationRef: "admin", PlatformAdmin: true}
	endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		ctx := context.WithValue(r.Context(), identityKey{}, adminIdentity)
		withVerifiedMCPSession(mcpHandler).ServeHTTP(w, r.WithContext(ctx))
	}))
	defer endpoint.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	client := mcp.NewClient(&mcp.Implementation{Name: "migration-test", Version: "1"}, nil)
	session, err := client.Connect(ctx, &mcp.StreamableClientTransport{
		Endpoint: endpoint.URL,
		HTTPClient: &http.Client{Transport: platformAuthTransport{
			base: http.DefaultTransport, token: "fixture", header: "Authorization",
		}},
		DisableStandaloneSSE: true,
	}, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer session.Close()

	listed, err := session.ListTools(ctx, nil)
	if err != nil || len(listed.Tools) != 5 || listed.Tools[0].Name != "pg_re8ch_execute_sql" ||
		listed.Tools[1].Name != "pg_re8ch_list_migrations" || listed.Tools[2].Name != "pg_re8ch_list_tables" ||
		listed.Tools[3].Name != "pg_re8ch_migration_apply" || listed.Tools[4].Name != "pg_re8ch_migration_preview" {
		t.Fatalf("unexpected facade tools: %#v %v", listed, err)
	}
	readback, err := session.CallTool(ctx, &mcp.CallToolParams{Name: "pg_re8ch_execute_sql", Arguments: map[string]any{
		"query": "SELECT * FROM tenant_runtime.tool_registrations",
	}})
	if err != nil || readback.IsError {
		t.Fatalf("readback failed: %#v %v", readback, err)
	}
	tables, err := session.CallTool(ctx, &mcp.CallToolParams{Name: "pg_re8ch_list_tables", Arguments: map[string]any{
		"schemas": []any{"tenant_runtime", "public"}, "verbose": false,
	}})
	if err != nil || tables.IsError {
		t.Fatalf("table readback failed: %#v %v", tables, err)
	}
	deniedWrite, err := session.CallTool(ctx, &mcp.CallToolParams{Name: "pg_re8ch_execute_sql", Arguments: map[string]any{
		"query": "DELETE FROM tenant_runtime.tool_registrations",
	}})
	if err == nil && !deniedWrite.IsError {
		t.Fatal("mutating execute_sql reached the readback surface")
	}
	wrongProject, err := session.CallTool(ctx, &mcp.CallToolParams{Name: "pg_re8ch_execute_sql", Arguments: map[string]any{
		"project_id": "pg-identity", "query": "SELECT 1",
	}})
	if err == nil && !wrongProject.IsError {
		t.Fatal("readback accepted a different Supabase project")
	}
	query := "CREATE TABLE tenant_runtime.test(id bigint);"
	preview, err := session.CallTool(ctx, &mcp.CallToolParams{Name: "pg_re8ch_migration_preview", Arguments: map[string]any{
		"name": "tenant_runtime_state_v1", "query": query,
	}})
	if err != nil || preview.IsError {
		t.Fatalf("preview failed: %#v %v", preview, err)
	}
	plan := preview.StructuredContent.(map[string]any)
	if plan["projectId"] != pgRe8chProjectID || plan["database"] != pgRe8chRuntimeDatabase ||
		plan["tool"] != "postgres_admin_sql" || plan["decision"] != "preview" || plan["sqlSha256"] == "" || plan["planHash"] == "" {
		t.Fatalf("unsafe preview: %#v", plan)
	}
	apply := map[string]any{
		"name": "tenant_runtime_state_v1", "query": query,
		"planHash": plan["planHash"], "approvalId": "re8ch/service-backend#3469",
		"idempotencyKey": "issue-3469-tenant-runtime-v1",
	}
	for range 2 {
		result, callErr := session.CallTool(ctx, &mcp.CallToolParams{Name: "pg_re8ch_migration_apply", Arguments: apply})
		if callErr != nil || result.IsError {
			t.Fatalf("apply/replay failed: %#v %v", result, callErr)
		}
	}
	if previewCalls.Load() != 1 || applyCalls.Load() != 1 {
		t.Fatalf("migration was not idempotent: previews=%d applies=%d", previewCalls.Load(), applyCalls.Load())
	}

	changedPlan, _, err := pgRe8chMigrationPlan("tenant_runtime_state_v1", query+" SELECT 1;")
	if err != nil || changedPlan["sqlSha256"] == plan["sqlSha256"] {
		t.Fatal("changed SQL did not change the plan")
	}
	changedQuery := query + " SELECT 1;"
	_, changedHash, err := pgRe8chMigrationPlan("tenant_runtime_state_v1", changedQuery)
	if err != nil {
		t.Fatal(err)
	}
	changedApply := map[string]any{
		"name": "tenant_runtime_state_v1", "query": changedQuery,
		"planHash": changedHash, "approvalId": "re8ch/service-backend#3469",
		"idempotencyKey": "issue-3469-tenant-runtime-v1",
	}
	conflict, err := session.CallTool(ctx, &mcp.CallToolParams{Name: "pg_re8ch_migration_apply", Arguments: changedApply})
	if err == nil && !conflict.IsError {
		t.Fatal("idempotencyKey reuse with changed SQL was accepted")
	}
	if applyCalls.Load() != 1 {
		t.Fatal("rejected idempotency conflict reached Supabase")
	}
}

func TestPgRe8chMigrationPlanRejectsUnboundedInput(t *testing.T) {
	for _, input := range []pgRe8chMigrationPreviewInput{
		{Name: "Bad-Name", Query: "SELECT 1"},
		{Name: "ok_name", Query: ""},
	} {
		if _, _, err := pgRe8chMigrationPlan(input.Name, input.Query); err == nil {
			t.Fatalf("unsafe input accepted: %#v", input)
		}
	}
}

func TestPgRe8chPublicResourceMetadataAndAnonymousDenial(t *testing.T) {
	t.Setenv("PG_RE8CH_PUBLIC_MCP_URL", "https://pg-re8ch-mcp.service.re8ch.com/mcp")
	t.Setenv("PG_RE8CH_RESOURCE_METADATA_URL", "https://pg-re8ch-mcp.service.re8ch.com/.well-known/oauth-protected-resource/mcp")
	s := &server{}
	handler := s.handler()

	metadata := httptest.NewRecorder()
	handler.ServeHTTP(metadata, httptest.NewRequest(http.MethodGet, "/.well-known/oauth-protected-resource/pg-re8ch/mcp", nil))
	var document map[string]any
	if metadata.Code != http.StatusOK || json.Unmarshal(metadata.Body.Bytes(), &document) != nil || document["resource"] != "https://pg-re8ch-mcp.service.re8ch.com/mcp" {
		t.Fatalf("invalid resource metadata: status=%d body=%s", metadata.Code, metadata.Body.String())
	}

	denied := httptest.NewRecorder()
	handler.ServeHTTP(denied, httptest.NewRequest(http.MethodPost, "/pg-re8ch/mcp", nil))
	if denied.Code != http.StatusUnauthorized || denied.Header().Get("WWW-Authenticate") != `Bearer realm="https://db-rw.re8ch.com/auth/v1", resource_metadata="https://pg-re8ch-mcp.service.re8ch.com/.well-known/oauth-protected-resource/mcp"` {
		t.Fatalf("anonymous MCP denial lost metadata: status=%d header=%q", denied.Code, denied.Header().Get("WWW-Authenticate"))
	}
}

func TestMigrationBackendResultEnvelopes(t *testing.T) {
	for _, tt := range []struct {
		name   string
		result *mcp.CallToolResult
		valid  bool
	}{
		{"structured", &mcp.CallToolResult{StructuredContent: map[string]any{"status": "planned"}}, true},
		{"native JSON", &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: `{"status":"planned"}`}}}, true},
		{"nil", nil, false},
		{"backend error", &mcp.CallToolResult{IsError: true, StructuredContent: map[string]any{"status": "planned"}}, false},
		{"array", &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: `[]`}}}, false},
		{"null", &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: `null`}}}, false},
		{"trailing data", &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: `{} {}`}}}, false},
		{"conflicting shape", &mcp.CallToolResult{StructuredContent: []any{}, Content: []mcp.Content{&mcp.TextContent{Text: `{}`}}}, false},
		{"multiple blocks", &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: `{}`}, &mcp.TextContent{Text: `{}`}}}, false},
	} {
		t.Run(tt.name, func(t *testing.T) {
			_, err := migrationBackendResult(tt.result)
			if (err == nil) != tt.valid {
				t.Fatalf("valid=%v err=%v", tt.valid, err)
			}
		})
	}
}
