package main

import (
	"context"
	"encoding/json"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"net/http"
	"slices"
	"strings"
	"sync"
	"time"
)

type activeMCPServerKey struct{}
type activeMCPServer struct {
	server       *mcp.Server
	identity     identity
	dynamic      []string
	epoch        string
	plugin       bool
	projectionMu sync.Mutex
	requests     int
}
type activeMCPServers struct {
	mu      sync.Mutex
	entries map[string]*activeMCPServer
	names   func(identity) []string
}

// Modern subscriptions span HTTP requests. Share their registry only while a
// request is active; closing the last request releases it, without an idle user
// cache, retained credentials, session TTL or another controller.
func (a *activeMCPServers) handler(next http.Handler, factory func(*http.Request) *mcp.Server) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		id, ok := r.Context().Value(identityKey{}).(identity)
		if !ok {
			next.ServeHTTP(w, r)
			return
		}
		id.Token = ""
		raw, _ := json.Marshal(struct {
			Identity identity
			Endpoint string
		}{id, r.URL.Path})
		key := string(raw)
		a.mu.Lock()
		if a.entries == nil {
			a.entries = map[string]*activeMCPServer{}
		}
		entry := a.entries[key]
		if entry == nil {
			entry = &activeMCPServer{server: factory(r), identity: id, plugin: pluginPublication(r.Context())}
			if a.names != nil {
				entry.dynamic = a.names(id)
				if entry.plugin {
					entry.dynamic = slices.DeleteFunc(entry.dynamic, func(name string) bool { return !strings.HasPrefix(name, "oas_") })
				}
			}
			a.entries[key] = entry
		}
		entry.requests++
		a.mu.Unlock()
		defer func() {
			a.mu.Lock()
			entry.requests--
			if entry.requests == 0 {
				delete(a.entries, key)
			}
			a.mu.Unlock()
		}()
		next.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), activeMCPServerKey{}, entry.server)))
	})
}

func (a *activeMCPServers) refreshCatalog(s *server, tenant string) bool {
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	return a.refreshCatalogMatching(ctx, s, func(current string) bool { return tenant == "*" || current == tenant })
}

func (a *activeMCPServers) refreshCatalogMatching(ctx context.Context, s *server, matches func(string) bool) bool {
	a.mu.Lock()
	var entries []*activeMCPServer
	for _, entry := range a.entries {
		if matches(entry.identity.Tenant) {
			entries = append(entries, entry)
		}
	}
	a.mu.Unlock()
	type snapshot struct {
		entries []mcpCatalogEntry
		err     error
	}
	byTenant := map[string]snapshot{}
	keys := map[string]string{}
	succeeded := true
	for _, entry := range entries {
		view, ok := byTenant[entry.identity.Tenant]
		if !ok {
			view.entries, view.err = s.projectionEntries(ctx, entry.identity.Tenant)
			byTenant[entry.identity.Tenant] = view
			if view.err == nil {
				keys[entry.identity.Tenant] = s.projectionRefreshKey(view.entries)
			}
		}
		if view.err != nil {
			succeeded = false
			continue
		}
		entry.projectionMu.Lock()
		epoch := keys[entry.identity.Tenant]
		if entry.epoch == epoch {
			entry.projectionMu.Unlock()
			continue
		}
		selected := view.entries
		if entry.plugin {
			selected = nil
			for _, item := range view.entries {
				if item.operation != nil && !entry.identity.Service {
					selected = append(selected, item)
				}
			}
		}
		next := s.installCatalogProjection(entry.server, entry.identity, selected)
		retained := map[string]bool{}
		for _, name := range next {
			retained[name] = true
		}
		var removed []string
		for _, name := range entry.dynamic {
			if !retained[name] {
				removed = append(removed, name)
			}
		}
		if len(removed) > 0 {
			entry.server.RemoveTools(removed...)
		}
		entry.dynamic = next
		entry.epoch = epoch
		entry.projectionMu.Unlock()
	}
	return succeeded
}
