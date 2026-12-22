package main

import (
	"context"
	"net/http"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// This internal transport has no plugin registrations or long-lived sessions.
// Each request gets only the current organization's active OpenAPI operations.
func (s *server) catalogOpenAPIMCP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	id, ok := s.selfServiceMember(w, r)
	if !ok {
		return
	}
	if id.Subject == "" || id.OrganizationRef != id.Tenant || len(r.Header.Values("X-RE8CH-Tenant")) != 1 || len(r.Header.Values("Authorization")) != 1 {
		writeJSON(w, 403, map[string]string{"error": "organization mismatch"})
		return
	}
	s.serveCatalogOperations(w, r, id)
}

func (s *server) serveCatalogOperations(w http.ResponseWriter, r *http.Request, id identity) {
	if s.catalogAuthority == nil {
		writeJSON(w, 503, map[string]string{"error": "catalog unavailable"})
		return
	}
	entries, err := s.openAPICatalog(r.Context(), id.Tenant)
	if err != nil {
		writeJSON(w, 503, map[string]string{"error": "catalog unavailable"})
		return
	}
	ms := mcp.NewServer(&mcp.Implementation{Name: "re8ch-catalog-openapi", Version: "1"}, nil)
	ms.AddReceivingMiddleware(verifiedMCPSessionIdentity, catalogEpochMiddleware, s.diagnostics().middleware, mcpToolTelemetry.middleware)
	s.installCatalogProjection(ms, id, entries)
	handler := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true, MaxRequestBodyBytes: 1 << 20})
	withVerifiedMCPSession(handler).ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
}
