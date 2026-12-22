package main

import (
	"context"
	"encoding/json"
	"errors"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func (s *server) authoritativeCatalog(ctx context.Context, tenant string) ([]mcpCatalogEntry, error) {
	rows, err := s.catalogAuthority.QueryContext(ctx, `SELECT server_ref,owner_org_ref,slug,revision_ref,
		activation_sequence,revision_definition,audience_org_ref,tool_name,input_schema,tool_definition,definition_sha256,schema_sha256
		FROM bifurcate.active_mcp_catalog WHERE audience_org_ref=$1
		ORDER BY server_ref,activation_sequence,tool_name`, tenant)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	byRevision := map[string]*mcpCatalogEntry{}
	var order []string
	for rows.Next() {
		var serverRef, owner, slug, revision, audience, toolName string
		var sequence int64
		var definitionSHA256, schemaSHA256 string
		var definitionRaw, schemaRaw, toolRaw []byte
		if err = rows.Scan(&serverRef, &owner, &slug, &revision, &sequence, &definitionRaw, &audience, &toolName, &schemaRaw, &toolRaw, &definitionSHA256, &schemaSHA256); err != nil {
			return nil, err
		}
		entry := byRevision[revision]
		if entry == nil {
			entry = &mcpCatalogEntry{Revision: revision, State: "active", DefinitionSHA256: definitionSHA256, ActivationSequence: sequence}
			if err = json.Unmarshal(definitionRaw, &entry.Definition); err != nil {
				return nil, err
			}
			entry.Definition.ServiceName = slug
			entry.Definition.AudienceOrgRefs = []string{audience}
			byRevision[revision] = entry
			order = append(order, revision)
		}
		var schema map[string]any
		var toolDefinition struct {
			Description  string               `json:"description"`
			UpstreamName string               `json:"upstreamName"`
			Annotations  *mcp.ToolAnnotations `json:"annotations"`
		}
		if err = json.Unmarshal(schemaRaw, &schema); err != nil {
			return nil, err
		}
		if err = json.Unmarshal(toolRaw, &toolDefinition); err != nil {
			return nil, err
		}
		entry.Definition.Tools = append(entry.Definition.Tools, mcpCatalogTool{SourceSchemaSHA256: schemaSHA256, Name: toolName, UpstreamName: toolDefinition.UpstreamName, Description: toolDefinition.Description, InputSchema: schema, Annotations: toolDefinition.Annotations})
	}
	entries := make([]mcpCatalogEntry, 0, len(order))
	for _, revision := range order {
		entry := *byRevision[revision]
		if !strings.HasPrefix(entry.Definition.Class, "integration.mcp.") {
			return nil, errors.New("dynamic Catalog revision attempted to enter the protected static lane")
		}
		entries = append(entries, entry)
	}
	if err := rows.Err(); err != nil {
		return nil, err
	}
	operations, err := s.openAPICatalog(ctx, tenant)
	if err != nil {
		return nil, err
	}
	return append(entries, operations...), nil
}

// The outbox remains available to legacy consumers. Refreshing a gateway never
// depends on winning its global claim: every replica receives commit signals.
func (s *server) pollCatalogProjection(ctx context.Context) {
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	rows, err := s.catalogAuthority.QueryContext(ctx, `SELECT event_id FROM bifurcate_api.claim_mcp_catalog_projection_events(100)`)
	if err != nil {
		if s.catalogServers != nil {
			s.catalogServers.refreshCatalogMatching(ctx, s, func(string) bool { return true })
		}
		return
	}
	var events []int64
	for rows.Next() {
		var id int64
		if rows.Scan(&id) != nil {
			rows.Close()
			return
		}
		events = append(events, id)
	}
	err = rows.Err()
	rows.Close()
	if err != nil {
		return
	}
	if s.catalogServers != nil && !s.catalogServers.refreshCatalogMatching(ctx, s, func(string) bool { return true }) {
		return
	}
	if len(events) > 0 {
		_, _ = s.catalogAuthority.ExecContext(ctx, `SELECT bifurcate_api.ack_mcp_catalog_projection_event(id) FROM unnest($1::bigint[]) AS id`, events)
	}
}
