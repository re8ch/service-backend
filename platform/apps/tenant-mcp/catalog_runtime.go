package main

import (
	"context"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"net/http"
	"time"
)

// Public Catalog sessions retain live revision updates. There is no plugin,
// administration or provider-management surface on this listener.
func (s *server) catalogRuntimeHandler() http.Handler {
	endpoint, _, _, _ := s.authenticatedTransports(func(r *http.Request) *mcp.Server {
		if active, ok := r.Context().Value(activeMCPServerKey{}).(*mcp.Server); ok {
			return active
		}
		id, _ := r.Context().Value(identityKey{}).(identity)
		ms := mcp.NewServer(&mcp.Implementation{Name: "re8ch-catalog-runtime", Version: "1"}, &mcp.ServerOptions{Capabilities: &mcp.ServerCapabilities{Tools: &mcp.ToolCapabilities{ListChanged: true}}})
		ms.AddReceivingMiddleware(verifiedMCPSessionIdentity, catalogEpochMiddleware, s.diagnostics().middleware, mcpToolTelemetry.middleware)
		s.registerTenantAccessStatusTool(ms)
		s.registerOrganizationContextTools(ms)
		// Strata's deployed registry reader checks both descriptors before a lookup.
		if id.Service || id.Tenant != "" {
			s.registerSelectedServiceTools(ms, "service_instance_list")
			s.registerSelectedHarborTools(ms, true, "runtime_image_catalog")
		}
		if !id.Service && id.Tenant != "" {
			_, _ = s.registerCatalogProjection(ms, id)
		}
		return ms
	})
	mux := http.NewServeMux()
	mux.HandleFunc("POST /internal/source-credentials/revoke", s.githubSourceRevokeHTTP)
	mux.Handle("/mcp", s.diagnostics().http(endpoint))
	mux.Handle("POST /internal/openapi/mcp", s.diagnostics().http(http.HandlerFunc(s.catalogOpenAPIMCP)))
	mux.HandleFunc("GET /.well-known/oauth-protected-resource/mcp", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]any{"resource": catalogAcceptanceResource, "authorization_servers": []string{supabaseIssuer}, "bearer_methods_supported": []string{"header"}, "scopes_supported": []string{"openid", "profile", "email", "offline_access"}})
	})
	mux.HandleFunc("GET /livez", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]string{"status": "ok", "profile": "catalog-runtime"})
	})
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
		defer cancel()
		if s.catalogAuthority == nil || s.catalogAuthority.PingContext(ctx) != nil {
			writeJSON(w, 503, map[string]string{"status": "not-ready"})
			return
		}
		writeJSON(w, 200, map[string]string{"status": "ready", "profile": "catalog-runtime"})
	})
	mux.HandleFunc("GET /metrics", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
		mcpToolTelemetry.writePrometheus(w)
		s.diagnostics().writePrometheusStatus(w)
	})
	return mux
}
