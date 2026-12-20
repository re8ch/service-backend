package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"strings"

	"github.com/google/jsonschema-go/jsonschema"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const modelAudience = "https://api.re8ch.com"

type modelOperation struct{ method, path, scope string }

var modelOperations = map[string]modelOperation{
	"model_gateway_catalog": {"get", "/self-service/models", "model:read"},
	"model_gateway_chat":    {"post", "/self-service/models/chat", "model:chat"},
}

func (o modelOperation) matches(entry mcpCatalogEntry) bool {
	op := entry.operation
	return op != nil && op.Owner == "re8ch" && op.Audience == modelAudience &&
		op.Method == o.method && entry.Definition.Endpoint == modelAudience+o.path &&
		sameScopes(op.Scopes, []string{o.scope})
}

func (s *server) modelOpenAPIHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	id, ok := s.selfServiceMember(w, r)
	if !ok {
		return
	}
	deny := func() { writeJSON(w, 403, map[string]string{"error": "model operation unavailable"}) }
	if s.catalogAuthority == nil {
		deny()
		return
	}
	entries, err := s.openAPICatalog(r.Context(), id.Tenant)
	if err != nil {
		deny()
		return
	}
	s.serveCatalogModel(w, r, id, entries)
}

func (s *server) serveCatalogModel(w http.ResponseWriter, r *http.Request, id identity, entries []mcpCatalogEntry) {
	deny := func() { writeJSON(w, 403, map[string]string{"error": "model operation unavailable"}) }
	var selected *mcpCatalogEntry
	for i, entry := range entries {
		o, known := modelOperations[entry.Definition.ServiceName]
		if known && o.method == strings.ToLower(r.Method) && o.path == r.URL.Path && o.matches(entry) {
			if selected != nil {
				deny()
				return
			}
			selected = &entries[i]
		}
	}
	if selected == nil {
		deny()
		return
	}
	args := map[string]any{}
	invalid := func() { writeJSON(w, 400, map[string]string{"error": "invalid model request"}) }
	if r.URL.RawQuery != "" {
		invalid()
		return
	}
	if r.Method == http.MethodPost {
		typ, _, _ := mime.ParseMediaType(r.Header.Get("Content-Type"))
		decoder := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20))
		if typ != "application/json" || decoder.Decode(&args) != nil || args == nil || decoder.Decode(new(any)) != io.EOF {
			invalid()
			return
		}
	} else if r.ContentLength != 0 {
		invalid()
		return
	}
	ctx := context.WithValue(r.Context(), identityKey{}, id)
	result, err := s.invokeCatalogHTTP(ctx, *selected, args)
	if err != nil {
		var failure *modelGatewayFailure
		if errors.As(err, &failure) {
			writeJSON(w, 502, map[string]string{"error": "model request failed; do not retry automatically"})
			return
		}
		deny()
		return
	}
	writeJSON(w, 200, json.RawMessage(result.Content[0].(*mcp.TextContent).Text))
}

// Catalog projection equality compares the operation across fresh database reads.
// Keep compiled schemas with their validation call, outside that identity.
func validModelInput(entry mcpCatalogEntry, args map[string]any) bool {
	if len(entry.Definition.Tools) != 1 {
		return false
	}
	encoded, err := json.Marshal(entry.Definition.Tools[0].InputSchema)
	var checked jsonschema.Schema
	if err != nil || json.Unmarshal(encoded, &checked) != nil {
		return false
	}
	resolved, err := checked.Resolve(nil)
	return err == nil && resolved.Validate(args) == nil
}
