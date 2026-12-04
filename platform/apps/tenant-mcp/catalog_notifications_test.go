package main

import (
	"context"
	"errors"
	"testing"
	"time"

	"github.com/jackc/pgx/v5/pgconn"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestCatalogSignalOnlyRefreshesAffectedTenant(t *testing.T) {
	s := catalogFixture(t)
	s.catalogServers = &activeMCPServers{entries: map[string]*activeMCPServer{}}
	for _, tenant := range []string{"acme", "other"} {
		s.catalogServers.entries[tenant] = &activeMCPServer{server: mcp.NewServer(&mcp.Implementation{Name: tenant, Version: "1"}, nil), identity: identity{Tenant: tenant}, epoch: "before"}
	}
	if !s.refreshCatalogSignal(context.Background(), catalogTenantSignal("acme")) {
		t.Fatal("refresh failed")
	}
	if s.catalogServers.entries["acme"].epoch == "before" {
		t.Fatal("affected session not refreshed")
	}
	if s.catalogServers.entries["other"].epoch != "before" {
		t.Fatal("unrelated tenant refreshed")
	}
	for _, signal := range []string{"acme", "*", string(make([]byte, 64))} {
		if s.refreshCatalogSignal(context.Background(), signal) {
			t.Fatalf("accepted malformed signal %q", signal)
		}
	}
}

type interruptedCatalogStream struct{ calls int }

func (s *interruptedCatalogStream) WaitForNotification(ctx context.Context) (*pgconn.Notification, error) {
	s.calls++
	if _, ok := ctx.Deadline(); !ok {
		return nil, errors.New("missing reconciliation deadline")
	}
	return nil, errors.New("connection lost")
}

func TestCatalogReconnectSnapshotsBeforeWaiting(t *testing.T) {
	s := catalogFixture(t)
	entry := &activeMCPServer{server: mcp.NewServer(&mcp.Implementation{Name: "reconnected", Version: "1"}, nil), identity: identity{Tenant: "acme"}, epoch: "missed-commit"}
	s.catalogServers = &activeMCPServers{entries: map[string]*activeMCPServer{"acme": entry}}
	stream := &interruptedCatalogStream{}
	if err := s.consumeCatalogStream(context.Background(), stream, time.Second); err == nil {
		t.Fatal("disconnect was hidden")
	}
	if stream.calls != 1 || entry.epoch == "missed-commit" {
		t.Fatal("reconnect did not reconcile missed commit")
	}
}
