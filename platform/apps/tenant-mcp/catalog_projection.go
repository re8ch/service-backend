package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"reflect"
	"sort"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func projectionEpoch(entries []mcpCatalogEntry) string {
	rows := make([]string, 0, len(entries))
	for _, entry := range entries {
		raw, _ := json.Marshal(entry)
		rows = append(rows, string(raw))
	}
	sort.Strings(rows)
	raw, _ := json.Marshal(rows)
	digest := sha256.Sum256(raw)
	return "sha256:" + hex.EncodeToString(digest[:])
}

// Endpoint registry updates can make an unchanged Catalog revision callable.
// Include only routing identity, never credentials, in the refresh key.
func (s *server) projectionRefreshKey(entries []mcpCatalogEntry) string {
	routes := map[string]string{}
	for name, module := range s.moduleRegistry().snapshot() {
		routes[name] = module.backend.URL
	}
	raw, _ := json.Marshal(routes)
	digest := sha256.Sum256(raw)
	return projectionEpoch(entries) + ":" + hex.EncodeToString(digest[:])
}

func (s *server) projectionEntries(ctx context.Context, tenant string) ([]mcpCatalogEntry, error) {
	if s.catalogAuthority != nil {
		return s.authoritativeCatalog(ctx, tenant)
	}
	entries, _, err := s.mcpCatalog(ctx, tenant)
	return entries, err
}

// Check the current authority before dispatch, even when an old consumer or
// another replica still holds the previous tool descriptor. Never retry a call.
func (s *server) validateProjectedCall(ctx context.Context, id identity, expected mcpCatalogEntry, tool mcpCatalogTool) error {
	caller, err := identityFrom(ctx)
	if err != nil || caller.Tenant != id.Tenant || caller.Subject != id.Subject || caller.Service != id.Service {
		return errors.New("CATALOG_IDENTITY_CHANGED: start a new authenticated MCP session for the active organization")
	}
	entries, err := s.projectionEntries(ctx, caller.Tenant)
	if err != nil {
		return errors.New("CATALOG_UNAVAILABLE: invocation denied until current authority can be verified")
	}
	wanted, _ := json.Marshal(tool)
	for _, entry := range entries {
		if entry.State != "active" || entry.Revision != expected.Revision || !reflect.DeepEqual(entry.operation, expected.operation) || entry.Definition.Endpoint != expected.Definition.Endpoint || entry.Definition.BindingRef != expected.Definition.BindingRef {
			continue
		}
		if strings.HasPrefix(entry.Definition.Class, "integration.mcp.") && !containsString(entry.Definition.AudienceOrgRefs, caller.Tenant) {
			continue
		}
		for _, current := range entry.Definition.Tools {
			raw, _ := json.Marshal(current)
			if string(raw) == string(wanted) {
				return nil
			}
		}
	}
	return errors.New("CATALOG_STALE: tool revision is no longer active; refresh tools/list or reconnect with the active organization")
}

func containsString(values []string, wanted string) bool {
	for _, value := range values {
		if value == wanted {
			return true
		}
	}
	return false
}

func (s *server) catalogProjectionNames(id identity) []string {
	if id.Tenant == "" || s.ledger == nil {
		return nil
	}
	var entries []mcpCatalogEntry
	var err error
	if s.catalogAuthority != nil {
		entries, err = s.authoritativeCatalog(context.Background(), id.Tenant)
	} else {
		entries, _, err = s.mcpCatalog(context.Background(), id.Tenant)
	}
	if err != nil {
		return nil
	}
	var names []string
	for _, entry := range entries {
		if entry.State != "active" || (strings.HasPrefix(entry.Definition.Class, "integration.mcp.") && !containsString(entry.Definition.AudienceOrgRefs, id.Tenant)) {
			continue
		}
		for _, tool := range entry.Definition.Tools {
			names = append(names, tool.Name)
		}
	}
	return names
}

// registerCatalogProjection republishes only definitions whose endpoint is
// already bound by the reviewed module registry. Catalog selects revisions and
// schemas; it cannot inject an endpoint or credential into the execution plane.
func (s *server) registerCatalogProjection(ms *mcp.Server, id identity) ([]string, error) {
	if id.Tenant == "" || s.ledger == nil {
		return nil, nil
	}
	var entries []mcpCatalogEntry
	var err error
	if s.catalogAuthority != nil {
		entries, err = s.authoritativeCatalog(context.Background(), id.Tenant)
	} else {
		entries, _, err = s.mcpCatalog(context.Background(), id.Tenant)
	}
	if err != nil {
		return nil, err
	}
	return s.installCatalogProjection(ms, id, entries), nil
}

func (s *server) installCatalogProjection(ms *mcp.Server, id identity, entries []mcpCatalogEntry) []string {
	registry := s.moduleRegistry()
	modules := registry.snapshot()
	epoch := projectionEpoch(entries)
	var names []string
	for _, entry := range entries {
		definition := entry.Definition
		if entry.State != "active" || (strings.HasPrefix(definition.Class, "integration.mcp.") && !containsString(definition.AudienceOrgRefs, id.Tenant)) {
			continue
		}
		backend := ""
		for name, module := range modules {
			if module.backend.URL == definition.Endpoint {
				backend = name
				break
			}
		}
		if backend == "" && entry.operation == nil {
			continue
		}
		for _, published := range definition.Tools {
			toolName := published.Name
			if entry.operation == nil && strings.HasPrefix(toolName, "oas_") {
				continue
			}
			upstreamName := published.UpstreamName
			if upstreamName == "" {
				upstreamName = toolName
			}
			backendName := backend
			description := published.Description
			if description == "" {
				description = "Catalog-published tool from " + definition.ServiceName + "."
			}
			annotations := published.Annotations
			if annotations == nil {
				destructive, openWorld := true, true
				annotations = &mcp.ToolAnnotations{DestructiveHint: &destructive, OpenWorldHint: &openWorld}
			}
			schema, _ := json.Marshal(published.InputSchema)
			schemaHash := sha256.Sum256(schema)
			mcp.AddTool(ms, &mcp.Tool{Meta: mcp.Meta{"re8ch.com/catalog": map[string]any{"tenantRef": id.Tenant, "epoch": epoch, "revision": entry.Revision, "definitionSha256": entry.DefinitionSHA256, "activationSequence": entry.ActivationSequence, "sourceSchemaSha256": published.SourceSchemaSHA256, "schemaSha256": hex.EncodeToString(schemaHash[:]), "refresh": "tools/list_changed; refresh tools/list or reconnect"}}, Name: toolName, Description: description, InputSchema: published.InputSchema, Annotations: annotations},
				func(ctx context.Context, _ *mcp.CallToolRequest, arguments map[string]any) (*mcp.CallToolResult, any, error) {
					if err := s.validateProjectedCall(ctx, id, entry, published); err != nil {
						return nil, nil, err
					}
					if entry.operation != nil {
						result, err := s.invokeCatalogHTTP(ctx, entry, arguments)
						return result, nil, err
					}
					value, err := registry.call(ctx, backendName, func(session *mcp.ClientSession) (any, error) {
						return session.CallTool(ctx, &mcp.CallToolParams{Name: upstreamName, Arguments: arguments})
					})
					if err != nil {
						return nil, nil, err
					}
					return value.(*mcp.CallToolResult), nil, nil
				})
			names = append(names, toolName)
		}
	}
	return names
}
