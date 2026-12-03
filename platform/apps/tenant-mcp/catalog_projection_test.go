package main

import (
	"context"
	"database/sql"
	"fmt"
	"strings"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestCatalogProjectionPublishesSchemaAndNotifiesWithdrawal(t *testing.T) {
	s := catalogFixture(t)
	endpoint := "http://orders.platform.svc/mcp"
	s.modules = &platformRegistry{entries: map[string]*platformModule{"orders": {backend: platformBackend{URL: endpoint, AuthMode: "none"}}}}
	s.modulesOnce.Do(func() {})
	definitionValue := customCatalogDefinition("orders", endpoint, "acme")
	definitionValue.Tools = []mcpCatalogTool{{Name: "orders_search", UpstreamName: "list_orders", Description: "Search orders", InputSchema: map[string]any{"type": "object", "required": []any{"query"}, "properties": map[string]any{"query": map[string]any{"type": "string"}}}}}
	definition := &definitionValue
	applied, err := s.applyMCPCatalog(context.Background(), mcpCatalogCommand{Action: "apply", TenantRef: "acme", OperationKey: "register", Definition: definition}, "operator")
	if err != nil {
		t.Fatal(err)
	}
	ms := mcp.NewServer(&mcp.Implementation{Name: "catalog-projection-test", Version: "1"}, &mcp.ServerOptions{Capabilities: &mcp.ServerCapabilities{Tools: &mcp.ToolCapabilities{ListChanged: true}}})
	id := identity{Tenant: "acme", Subject: "user"}
	names, err := s.registerCatalogProjection(ms, id)
	if err != nil || len(names) != 1 || names[0] != "orders_search" {
		t.Fatalf("active revision was not projected: %v", names)
	}
	s.catalogServers = &activeMCPServers{entries: map[string]*activeMCPServer{"acme": {server: ms, identity: id, dynamic: names, requests: 1}}}
	left, right := mcp.NewInMemoryTransports()
	serverSession, err := ms.Connect(context.Background(), left, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer serverSession.Close()
	changed := make(chan struct{}, 1)
	client := mcp.NewClient(&mcp.Implementation{Name: "catalog-client", Version: "1"}, &mcp.ClientOptions{ToolListChangedHandler: func(context.Context, *mcp.ToolListChangedRequest) { changed <- struct{}{} }})
	clientSession, err := client.Connect(context.Background(), right, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer clientSession.Close()
	s.catalogServers.entries["acme"].epoch = s.projectionRefreshKey([]mcpCatalogEntry{{Revision: applied["revision"].(string), State: "active", Definition: definitionValue}})
	if !s.catalogServers.refreshCatalog(s, "acme") {
		t.Fatal("unchanged refresh failed")
	}
	select {
	case <-changed:
		t.Fatal("unchanged refresh emitted tools/list_changed")
	case <-time.After(30 * time.Millisecond):
	}
	listed, err := clientSession.ListTools(context.Background(), nil)
	if err != nil || len(listed.Tools) != 1 {
		t.Fatalf("projected tool is missing: %#v %v", listed, err)
	}
	schema, _ := listed.Tools[0].InputSchema.(map[string]any)
	if listed.Tools[0].Name != "orders_search" || schema["type"] != "object" {
		t.Fatalf("projected schema is wrong: %#v %v", listed, err)
	}
	metadata := listed.Tools[0].Meta["re8ch.com/catalog"].(map[string]any)
	if metadata["epoch"] == "" || metadata["revision"] != applied["revision"] || metadata["schemaSha256"] == "" {
		t.Fatalf("missing catalog provenance: %#v", metadata)
	}
	unavailable, err := sql.Open("sqlite", t.TempDir()+"/unavailable.db")
	if err != nil {
		t.Fatal(err)
	}
	unavailable.Close()
	s.catalogAuthority = unavailable
	s.catalogServers.refreshCatalog(s, "acme")
	listed, err = clientSession.ListTools(context.Background(), nil)
	if err != nil || len(listed.Tools) != 1 || listed.Tools[0].Name != "orders_search" {
		t.Fatalf("last valid projection was not retained: %#v %v", listed, err)
	}
	s.catalogAuthority = nil
	_, err = s.applyMCPCatalog(context.Background(), mcpCatalogCommand{Action: "withdraw", TenantRef: "acme", OperationKey: "withdraw", Revision: applied["revision"].(string)}, "operator")
	if err != nil {
		t.Fatal(err)
	}
	select {
	case <-changed:
	case <-time.After(time.Second):
		t.Fatal("withdrawal did not emit tools/list_changed")
	}
	listed, err = clientSession.ListTools(context.Background(), nil)
	if err != nil || len(listed.Tools) != 0 {
		t.Fatalf("withdrawn tool remains published: %#v %v", listed, err)
	}
}

func TestProjectedCallRevalidatesRevisionAndIdentity(t *testing.T) {
	s := catalogFixture(t)
	d := customCatalogDefinition("orders", "http://orders.platform.svc/mcp", "acme")
	d.Tools = []mcpCatalogTool{{Name: "orders_search", InputSchema: map[string]any{"type": "object"}}}
	applied, err := s.applyMCPCatalog(context.Background(), mcpCatalogCommand{Action: "apply", TenantRef: "acme", OperationKey: "register", Definition: &d}, "operator")
	if err != nil {
		t.Fatal(err)
	}
	entries, err := s.projectionEntries(context.Background(), "acme")
	if err != nil || len(entries) != 1 {
		t.Fatalf("entries: %v %v", entries, err)
	}
	id := identity{Tenant: "acme", Subject: "user"}
	ctx := context.WithValue(context.Background(), identityKey{}, id)
	if err := s.validateProjectedCall(ctx, id, entries[0], d.Tools[0]); err != nil {
		t.Fatal(err)
	}
	for _, caller := range []identity{{Tenant: "other", Subject: "user"}, {Tenant: "acme", Subject: "other"}, {Tenant: "acme", Subject: "user", Service: true}} {
		if err := s.validateProjectedCall(context.WithValue(ctx, identityKey{}, caller), id, entries[0], d.Tools[0]); err == nil {
			t.Fatal("changed principal was allowed")
		}
	}
	changed := d.Tools[0]
	changed.InputSchema = map[string]any{"type": "object", "required": []any{"query"}}
	if err := s.validateProjectedCall(ctx, id, entries[0], changed); err == nil {
		t.Fatal("changed schema was allowed")
	}
	_, err = s.applyMCPCatalog(ctx, mcpCatalogCommand{Action: "withdraw", TenantRef: "acme", OperationKey: "revoke", Revision: applied["revision"].(string)}, "operator")
	if err != nil {
		t.Fatal(err)
	}
	if err := s.validateProjectedCall(ctx, id, entries[0], d.Tools[0]); err == nil || !strings.Contains(err.Error(), "CATALOG_STALE") {
		t.Fatalf("cached withdrawn tool: %v", err)
	}
}

func TestProjectionEpochIsOrderIndependent(t *testing.T) {
	a := mcpCatalogEntry{Revision: "a", State: "active"}
	b := mcpCatalogEntry{Revision: "b", State: "active"}
	if projectionEpoch([]mcpCatalogEntry{a, b}) != projectionEpoch([]mcpCatalogEntry{b, a}) {
		t.Fatal("row order changed epoch")
	}
	b.State = "withdrawn"
	if projectionEpoch([]mcpCatalogEntry{a, b}) == projectionEpoch([]mcpCatalogEntry{a}) {
		t.Fatal("withdrawal did not change epoch")
	}
}

func TestProjectionRefreshKeyTracksReviewedEndpoints(t *testing.T) {
	s := &server{modules: &platformRegistry{entries: map[string]*platformModule{}}}
	s.modulesOnce.Do(func() {})
	before := s.projectionRefreshKey(nil)
	s.modules.entries["orders"] = &platformModule{backend: platformBackend{URL: "http://orders.platform.svc/mcp"}}
	if before == s.projectionRefreshKey(nil) {
		t.Fatal("newly bound endpoint did not invalidate projection")
	}
}

// Run on both revisions with -bench CatalogRefreshUnchanged -benchmem. This
// measures 100 active consumers of one tenant, without network timing noise.
func BenchmarkCatalogRefreshUnchanged(b *testing.B) {
	ledger, err := openLedger(b.TempDir() + "/ledger.db")
	if err != nil {
		b.Fatal(err)
	}
	defer ledger.Close()
	s := &server{ledger: ledger}
	s.modules = &platformRegistry{entries: map[string]*platformModule{}}
	s.modulesOnce.Do(func() {})
	active := &activeMCPServers{entries: map[string]*activeMCPServer{}}
	for i := 0; i < 100; i++ {
		active.entries[fmt.Sprint(i)] = &activeMCPServer{server: mcp.NewServer(&mcp.Implementation{Name: "bench", Version: "1"}, nil), identity: identity{Tenant: "acme", Subject: fmt.Sprint(i)}}
	}
	active.refreshCatalog(s, "acme")
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		if !active.refreshCatalog(s, "acme") {
			b.Fatal("refresh failed")
		}
	}
}
