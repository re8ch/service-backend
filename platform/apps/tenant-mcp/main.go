package main

import (
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

var legacyToolPrefixes = []string{"re8ch_review_demo.", "re8ch_tenant.", "re8ch."}
var mcpToolTelemetry = newToolTelemetry()

type publicSelfServiceKey struct{}
type pluginPublicationKey struct{}
type pgRe8chPublicationKey struct{}

func publicSelfService(ctx context.Context) bool {
	value, _ := ctx.Value(publicSelfServiceKey{}).(bool)
	return value
}

func pluginPublication(ctx context.Context) bool {
	value, _ := ctx.Value(pluginPublicationKey{}).(bool)
	return value
}

func pgRe8chPublication(ctx context.Context) bool {
	value, _ := ctx.Value(pgRe8chPublicationKey{}).(bool)
	return value
}

type searchInput struct {
	Query string `json:"query" jsonschema:"Search phrase describing the capability needed"`
}

type loadInput struct {
	SkillRef    string `json:"skillRef" jsonschema:"Published dynamic skill reference returned by dynamic_skill_search"`
	Instruction string `json:"instruction" jsonschema:"The user's current task in natural language"`
}

type submitInput struct {
	Name        string `json:"name" jsonschema:"Stable lowercase skill name"`
	Description string `json:"description" jsonschema:"What this tenant-specific workflow does"`
	Workflow    string `json:"workflow" jsonschema:"Instructions for the current Agent to follow after review"`
	Visibility  string `json:"visibility,omitempty" jsonschema:"Use personal to make the reviewed workflow visible only to this authenticated user; default is tenant"`
}

func (s *server) skillMCP(id identity) *mcp.Server {
	ms := mcp.NewServer(&mcp.Implementation{Name: "re8ch-tenant", Version: "0.4.0"}, &mcp.ServerOptions{Capabilities: &mcp.ServerCapabilities{Tools: &mcp.ToolCapabilities{ListChanged: true}, Resources: &mcp.ResourceCapabilities{}}})
	ms.AddReceivingMiddleware(verifiedMCPSessionIdentity, catalogEpochMiddleware, s.diagnostics().middleware, agentPresenceObserver, mcpToolTelemetry.middleware)
	s.registerTenantAccessStatusTool(ms)
	s.registerOrganizationContextTools(ms)
	if !id.Service && id.Subject != "" && id.Tenant == "" {
		return ms
	}
	s.registerSelfServiceCapabilitiesTool(ms)
	s.registerAgentDirectoryTools(ms)
	s.registerClaimTools(ms)
	s.registerNamespaceTools(ms)
	s.registerBYOCTools(ms)
	s.registerServiceTools(ms)
	s.registerServiceInstanceInvocationTools(ms)
	s.registerModelGatewayTools(ms)
	s.registerOpenOAuthTools(ms)
	s.registerHarborTools(ms, false)
	s.registerGrafanaTools(ms)
	s.registerCollaborationTools(ms)
	s.registerStalwartRelayTools(ms)
	s.registerKubernetesTools(ms)
	s.registerSecretTools(ms)
	s.registerExposureTools(ms)
	// The connector discovers the stable tool schema with its service identity,
	// then invokes it with the authenticated user's organization context. Publish
	// the schema to that discovery session as well; the tool handler still rejects
	// service identities and enforces the exact re8ch admin context on every call.
	if id.Service || (id.Tenant == "re8ch" && id.Role == "admin") {
		s.registerGitHubSourceCredentialTool(ms)
	}
	if !id.Service && id.Tenant == artcTenant() {
		s.registerArtcTools(ms)
	}
	// ToolHive discovers tools with its service credential. Publish these stable
	// entry points to that discovery session too; each call still requires an
	// authenticated platform administrator and the backend's own authorization.
	s.registerPlatformTools(ms)
	s.registerNetworkProductTools(ms, id)
	s.registerNativeServiceInstanceTools(ms)
	_, _ = s.registerCatalogProjection(ms, id)
	if id.PlatformAdmin && id.Tenant == "admin" && !id.Service {
		s.registerOrganizationTools(ms)
		s.registerUserTools(ms)
	}
	s.registerResources(ms, id)
	s.registerDynamicSkillTools(ms)
	return ms
}

func (s *server) registerTenantAccessStatusTool(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("tenant_access_status"), Name: "tenant_access_status", Description: "Report this session's runtime class and resource access state."},
		func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
			caller, ok := ctx.Value(identityKey{}).(identity)
			if !ok || caller.Service || caller.Subject == "" {
				return nil, nil, errors.New("an authenticated user is required")
			}
			status := map[string]any{
				"authenticated":               true,
				"tenantAuthorized":            caller.Tenant != "" || caller.RuntimeTenantRef != "",
				"resourceOperationsAvailable": caller.Tenant != "",
			}
			// This reports backend authorization, not publication to a model's
			// current tool list. A plugin review can exclude registered tools.
			status["platformAdminAuthorized"] = caller.PlatformAdmin
			status["platformToolsAvailable"] = caller.PlatformAdmin && caller.Tenant != ""
			if caller.PlatformAdmin && caller.Tenant != "" {
				status["platformToolDiscovery"] = "Inspect the current Re8ch model-callable tool list and each tool's input schema. Backend authorization does not prove plugin publication; execute an explicit operation only when that tool is exposed."
			} else {
				status["platformToolDiscovery"] = "Platform tools require a verified platform administrator session and an active organization; tenant admin role alone is insufficient."
			}
			accessStatus := caller.AccessStatus
			if accessStatus == "" {
				if caller.Tenant != "" {
					accessStatus = "ready"
				} else {
					accessStatus = "no_membership"
				}
			}
			status["status"] = accessStatus
			if caller.RecoveryAction != "" {
				status["recoveryAction"] = caller.RecoveryAction
			}
			if caller.OrganizationRef != "" {
				status["organizationRef"] = caller.OrganizationRef
			}
			if caller.RuntimeTenantRef != "" {
				status["runtimeTenantRef"] = caller.RuntimeTenantRef
			}
			if caller.Tenant == "" {
				if caller.RuntimeTenantRef != "" {
					status["reason"] = "shared runtime class resolved; resource operations are pending owner isolation"
				} else {
					status["reason"] = "no single active runtime tenant resolved"
				}
			}
			if caller.Token != "" {
				status["nativeAuthCompatibility"] = describeNativeAuthCompatibility(caller.Token)
			}
			appendCatalogSessionAcceptance(ctx, caller, status)
			return nil, status, nil
		})
}

// pluginMCP is the reviewed V3 publication surface. Provider-specific and
// administrator operations remain available on the internal /mcp endpoint;
// the official plugin publishes only organization-aware product entrypoints.
func (s *server) pluginMCP(id identity) *mcp.Server {
	ms := mcp.NewServer(&mcp.Implementation{Name: "re8ch-v3", Version: "1.0.3"}, &mcp.ServerOptions{Capabilities: &mcp.ServerCapabilities{Tools: &mcp.ToolCapabilities{ListChanged: true}, Resources: &mcp.ResourceCapabilities{}}})
	ms.AddReceivingMiddleware(verifiedMCPSessionIdentity, catalogEpochMiddleware, s.diagnostics().middleware, agentPresenceObserver, mcpToolTelemetry.middleware)
	s.registerTenantAccessStatusTool(ms)
	s.registerOrganizationContextTools(ms)
	if !id.Service && id.Subject != "" && id.Tenant == "" {
		return ms
	}
	s.registerSelfServiceCapabilitiesTool(ms)
	s.registerAgentDirectoryTools(ms)
	s.registerBYOCTools(ms)
	s.registerServiceTools(ms)
	s.registerServiceInstanceInvocationTools(ms)
	s.registerNetworkProductTools(ms, id)
	s.registerModelGatewayTools(ms)
	s.registerHarborTools(ms, true)
	s.registerGrafanaTools(ms)
	s.registerDynamicSkillTools(ms)
	if s.catalogAuthority != nil && !id.Service && id.Tenant != "" {
		if ops, err := s.openAPICatalog(context.Background(), id.Tenant); err == nil && len(ops) > 0 {
			s.installCatalogProjection(ms, id, ops)
		}
	}
	s.registerResources(ms, id)
	return ms
}

func (s *server) registerSelfServiceCapabilitiesTool(ms *mcp.Server) {
	tool := &mcp.Tool{Annotations: toolAnnotations("tenant_self_service_capabilities"), Name: "tenant_self_service_capabilities", Description: "Discover the authenticated active organization's resource operations, Ready namespaces, and current grant entitlements. A grant does not prove provider readiness. Start here before planning Workload, Service, Secret, or managed PublicEdge Exposure; search dynamic_skill_search for reviewed internal workflows."}
	var handler mcp.ToolHandlerFor[struct{}, any]
	handler = func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
		caller, err := identityFrom(ctx)
		if err != nil {
			return nil, nil, err
		}
		value, err := selfServiceCapabilities(ctx, caller)
		if err == nil {
			// Re-registering an existing tool is the SDK-supported way to emit
			// notifications/tools/list_changed to the session's subscription
			// stream. Stateless callers still receive the directory result and can
			// reconnect through the stateful initialize path when they want updates.
			mcp.AddTool(ms, tool, handler)
		}
		return nil, value, err
	}
	mcp.AddTool(ms, tool, handler)
}

func (s *server) publicSelfServiceMCP(id identity) *mcp.Server {
	ms := mcp.NewServer(&mcp.Implementation{Name: "re8ch-tenant-self-service", Version: "0.4.0"}, &mcp.ServerOptions{Capabilities: &mcp.ServerCapabilities{Tools: &mcp.ToolCapabilities{ListChanged: true}}})
	ms.AddReceivingMiddleware(verifiedMCPSessionIdentity, catalogEpochMiddleware, s.diagnostics().middleware, agentPresenceObserver, mcpToolTelemetry.middleware)
	if id.Service || id.Subject == "" || id.Tenant == "" {
		return ms
	}
	s.registerNamespaceTools(ms)
	s.registerClaimToolsNamed(ms, []string{"tenant_claim_plan", "tenant_claim_create", "tenant_claim_get", "tenant_claim_list", "tenant_claim_update", "tenant_claim_renew", "tenant_claim_cancel"})
	s.registerHarborTools(ms, true)
	s.registerGrafanaTools(ms)
	s.registerCollaborationTools(ms)
	s.registerServiceInstanceInvocationTools(ms)
	s.registerStalwartRelayTools(ms)
	s.registerModelGatewayTools(ms)
	return ms
}

func (s *server) registerDynamicSkillTools(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("dynamic_skill_search"), Name: "dynamic_skill_search", Description: "Search reviewed internal and tenant-specific workflows visible to the authenticated active organization. Use tenant_self_service_capabilities first for supported resource operations; use this search to find procedures and integrations not represented by static tools."},
		func(ctx context.Context, _ *mcp.CallToolRequest, input searchInput) (*mcp.CallToolResult, any, error) {
			id, err := ownerScopedIdentityFrom(ctx)
			if err != nil {
				return nil, nil, err
			}
			value, err := s.search(request{Tenant: id.Tenant, Subject: id.Subject, Query: input.Query})
			return nil, value, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("dynamic_skill_load"), Name: "dynamic_skill_load", Description: "Read a published workflow for a natural-language task. The current Agent interprets it using its existing tools and approvals."},
		func(ctx context.Context, _ *mcp.CallToolRequest, input loadInput) (*mcp.CallToolResult, any, error) {
			id, err := ownerScopedIdentityFrom(ctx)
			if err != nil {
				return nil, nil, err
			}
			value, err := s.load(request{Tenant: id.Tenant, Subject: id.Subject, SkillRef: input.SkillRef, Instruction: input.Instruction})
			return nil, value, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("dynamic_skill_submit"), Name: "dynamic_skill_submit", Description: "Submit a tenant workflow draft for platform review. Drafts cannot be loaded or executed."},
		func(ctx context.Context, _ *mcp.CallToolRequest, input submitInput) (*mcp.CallToolResult, any, error) {
			id, err := ownerScopedIdentityFrom(ctx)
			if err != nil {
				return nil, nil, err
			}
			if id.Role != "operator" && id.Role != "admin" {
				return nil, nil, errors.New("an operator tenant role is required")
			}
			value, err := s.submit(request{Tenant: id.Tenant, Subject: id.Subject, Name: input.Name, Description: input.Description, Workflow: input.Workflow, Visibility: input.Visibility}, false)
			return nil, value, err
		})
}

func writeJSON(w http.ResponseWriter, status int, value any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(value)
}

type mcpInitializeKey struct{}

func mcpInitialize(ctx context.Context) bool {
	initialize, _ := ctx.Value(mcpInitializeKey{}).(bool)
	return initialize
}

func mcpRequestHandler(r *http.Request, stateless, modern, stateful http.Handler) http.Handler {
	if pgRe8chPublication(r.Context()) {
		return stateless
	}
	handler := stateless
	if r.Method == http.MethodPost && r.Header.Get("Mcp-Session-Id") == "" && r.Header.Get("Mcp-Protocol-Version") >= "2026-07-28" {
		handler = modern
	}
	if mcpInitialize(r.Context()) || r.Header.Get("Mcp-Session-Id") != "" || r.Method == http.MethodGet || r.Method == http.MethodDelete {
		handler = stateful
	}
	return handler
}

func rewriteReviewDemoToolCall(r *http.Request) error {
	if r.Method != http.MethodPost || r.Body == nil {
		return nil
	}
	body, err := io.ReadAll(r.Body)
	if err != nil {
		return err
	}
	_ = r.Body.Close()
	r.Body = io.NopCloser(bytes.NewReader(body))

	var request any
	if json.Unmarshal(body, &request) != nil {
		return nil
	}
	// Discovery belongs to the stateless protocol. Marking it as initialization
	// routes it through the legacy transport, whose supportedVersions excludes
	// the very modern version the client is probing.
	initialize := containsMCPMethod(request, "initialize")
	originalName := ""
	if rpc, ok := request.(map[string]any); ok && rpc["method"] == "tools/call" {
		if params, ok := rpc["params"].(map[string]any); ok {
			originalName, _ = params["name"].(string)
		}
	}
	uses := []toolAliasUse{}
	changed := rewriteToolNames(request, &uses)
	if !changed {
		if initialize {
			*r = *r.WithContext(context.WithValue(r.Context(), mcpInitializeKey{}, true))
		}
		return nil
	}
	if originalName != "" && r.Header.Get("Mcp-Name") == originalName {
		canonical, _ := normalizeToolName(originalName)
		r.Header.Set("Mcp-Name", canonical)
	}
	normalized, err := json.Marshal(request)
	if err != nil {
		return err
	}
	r.Body = io.NopCloser(bytes.NewReader(normalized))
	r.ContentLength = int64(len(normalized))
	rctx := withToolAliasUses(r.Context(), uses)
	if initialize {
		rctx = context.WithValue(rctx, mcpInitializeKey{}, true)
	}
	*r = *r.WithContext(rctx)
	return nil
}

func containsMCPMethod(value any, method string) bool {
	switch request := value.(type) {
	case []any:
		for _, item := range request {
			if containsMCPMethod(item, method) {
				return true
			}
		}
	case map[string]any:
		return request["method"] == method
	}
	return false
}

func isMCPDiscoveryMethod(r *http.Request) bool {
	if r.Method != http.MethodPost || r.Body == nil {
		return false
	}
	body, err := io.ReadAll(r.Body)
	if err != nil {
		return false
	}
	_ = r.Body.Close()
	r.Body = io.NopCloser(bytes.NewReader(body))
	var request any
	if json.Unmarshal(body, &request) != nil {
		return false
	}
	rpc, ok := request.(map[string]any)
	if !ok {
		return false
	}
	method, _ := rpc["method"].(string)
	switch method {
	case "server/discover", "initialize", "notifications/initialized", "tools/list":
		return true
	default:
		return false
	}
}

func rewriteReviewDemoToolNames(value any) bool {
	return rewriteToolNames(value, nil)
}

func rewriteToolNames(value any, uses *[]toolAliasUse) bool {
	switch request := value.(type) {
	case []any:
		changed := false
		for _, item := range request {
			changed = rewriteToolNames(item, uses) || changed
		}
		return changed
	case map[string]any:
		if request["method"] != "tools/call" {
			return false
		}
		params, ok := request["params"].(map[string]any)
		if !ok {
			return false
		}
		name, ok := params["name"].(string)
		if !ok {
			return false
		}
		unprefixed := name
		for _, prefix := range legacyToolPrefixes {
			if strings.HasPrefix(unprefixed, prefix) {
				unprefixed = strings.TrimPrefix(unprefixed, prefix)
				break
			}
		}
		canonical, changed := normalizeToolName(name)
		if changed {
			params["name"] = canonical
			arguments, _ := params["arguments"].(map[string]any)
			if arguments == nil {
				arguments = map[string]any{}
				params["arguments"] = arguments
			}
			applyToolAliasArguments(unprefixed, arguments)
			if uses != nil {
				*uses = append(*uses, toolAliasUse{Alias: toolAliasMetricName(name), Canonical: canonical})
			}
			return true
		}
		return false
	default:
		return false
	}
}

func (s *server) handler() http.Handler {
	serverFor := func(req *http.Request) *mcp.Server {
		if active, ok := req.Context().Value(activeMCPServerKey{}).(*mcp.Server); ok {
			return active
		}
		id, _ := req.Context().Value(identityKey{}).(identity)
		if publicSelfService(req.Context()) {
			return s.publicSelfServiceMCP(id)
		}
		if pgRe8chPublication(req.Context()) {
			return s.pgRe8chAdminMCP()
		}
		if pluginPublication(req.Context()) {
			return s.pluginMCP(id)
		}
		return s.skillMCP(id)
	}
	mcpEndpoint, mcpHandler, modernHandler, statefulMCPHandler := s.authenticatedTransports(serverFor)
	mux := http.NewServeMux()
	mux.HandleFunc("GET /.well-known/openai-apps-challenge", openAIChallenge)
	mux.HandleFunc("GET /livez", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]string{"status": "ok", "profile": "tenant"})
	})
	mux.HandleFunc("GET /metrics", func(w http.ResponseWriter, _ *http.Request) {
		w.Header().Set("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
		mcpToolTelemetry.writePrometheus(w)
		s.diagnostics().writePrometheusStatus(w)
	})
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		ready, checks := s.readiness(r.Context())
		status := 503
		label := "not-ready"
		if ready {
			status, label = 200, "ready"
		}
		writeJSON(w, status, map[string]any{"status": label, "profile": "tenant", "checks": checks})
	})
	mux.HandleFunc("GET /healthz", func(w http.ResponseWriter, r *http.Request) { muxHandlerRedirect(w, r, "/readyz", mux) })
	mux.HandleFunc("GET /install", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		http.Redirect(w, r, "https://tools.re8ch.com/catalog", http.StatusFound)
	})
	metadataHandler := func(w http.ResponseWriter, r *http.Request) {
		origin := os.Getenv("PUBLIC_MCP_URL")
		if origin == "" {
			origin = "https://tenant.tools.re8ch.com/mcp"
		}
		if strings.HasSuffix(r.URL.Path, "/tenant-plugin/mcp") {
			origin = "https://tools.service.re8ch.com/tenant-plugin/mcp"
		}
		if strings.HasSuffix(r.URL.Path, "/tenant-self-service/mcp") {
			origin = "https://tools.service.re8ch.com/tenant-self-service/mcp"
		}
		if strings.HasSuffix(r.URL.Path, "/pg-re8ch/mcp") {
			origin = os.Getenv("PG_RE8CH_PUBLIC_MCP_URL")
			if origin == "" {
				origin = "https://pg-re8ch-mcp.service.re8ch.com/mcp"
			}
		}
		writeJSON(w, 200, map[string]any{"resource": origin, "authorization_servers": []string{supabaseIssuer}, "bearer_methods_supported": []string{"header"}, "scopes_supported": []string{"openid", "profile", "email", "offline_access"}})
	}
	mux.HandleFunc("GET /.well-known/oauth-protected-resource", metadataHandler)
	mux.HandleFunc("GET /.well-known/oauth-protected-resource/", metadataHandler)
	mux.HandleFunc("POST /oauth/token", s.exchangeToken)
	mux.HandleFunc("POST /oauth/token/compat", oauthTokenCompat)
	mux.HandleFunc("OPTIONS /doubao/auth/pair", s.doubaoPair)
	mux.HandleFunc("POST /doubao/auth/pair", s.doubaoPair)
	mux.HandleFunc("POST /doubao/auth/login", s.doubaoLogin)
	mux.HandleFunc("POST /doubao/auth/fetch-token", s.doubaoFetchToken)
	mux.HandleFunc("POST /doubao/auth/refresh-token", s.doubaoRefreshToken)
	mux.HandleFunc("POST /doubao/auth/delete-userinfo", s.doubaoDeleteUserInfo)
	mux.HandleFunc("OPTIONS /billing/usage", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Origin") != "https://auth.re8ch.com" {
			writeJSON(w, 403, map[string]string{"error": "forbidden"})
			return
		}
		billingHeaders(w, r)
		w.Header().Set("Access-Control-Allow-Methods", "GET, OPTIONS")
		w.Header().Set("Access-Control-Allow-Headers", "Authorization, X-RE8CH-Tenant")
		w.Header().Set("Access-Control-Max-Age", "600")
		w.WriteHeader(204)
	})
	mux.HandleFunc("GET /billing/usage", s.billingHTTP)
	mux.HandleFunc("OPTIONS /self-service/capabilities", func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Origin") != "https://auth.re8ch.com" {
			writeJSON(w, 403, map[string]string{"error": "forbidden"})
			return
		}
		billingHeaders(w, r)
		w.Header().Set("Access-Control-Allow-Methods", "GET, OPTIONS")
		w.Header().Set("Access-Control-Allow-Headers", "Authorization, X-RE8CH-Tenant")
		w.Header().Set("Access-Control-Max-Age", "600")
		w.WriteHeader(204)
	})
	mux.HandleFunc("GET /self-service/capabilities", s.selfServiceCapabilitiesHTTP)
	for _, operation := range modelOperations {
		mux.HandleFunc(strings.ToUpper(operation.method)+" "+operation.path, s.modelOpenAPIHTTP)
	}
	mux.HandleFunc("POST /internal/usage-events", s.receiveUsageHTTP)
	mux.HandleFunc("POST /internal/agent-session-custody", s.agentSessionCustodyHTTP)
	mux.HandleFunc("POST /internal/managed-agent-session-custody", s.managedAgentCustodyHTTP)
	mux.HandleFunc("POST /internal/managed-agent-event", s.managedAgentEventHTTP)
	mux.HandleFunc("POST /internal/source-credentials/revoke", s.githubSourceRevokeHTTP)
	mux.HandleFunc("POST /v1/collaboration/resolve", s.collaborationBrokerResolveHTTP)
	mux.Handle("POST /internal/openapi/mcp", s.diagnostics().http(http.HandlerFunc(s.catalogOpenAPIMCP)))
	mux.Handle("GET /internal/mcp/catalog", s.diagnostics().http(http.HandlerFunc(s.mcpCatalogHTTP)))
	mux.HandleFunc("GET /internal/mcp/catalog/events", s.mcpCatalogEventsHTTP)
	mux.HandleFunc("GET /credentials/redeem", func(w http.ResponseWriter, _ *http.Request) { credentialPage(w, redeemPage) })
	mux.HandleFunc("GET /credentials/adopt", func(w http.ResponseWriter, _ *http.Request) { credentialPage(w, adoptPage) })
	mux.HandleFunc("POST /credentials/redeem", s.redeemHTTP)
	mux.HandleFunc("POST /credentials/adopt", s.adoptHTTP)
	mux.HandleFunc("GET /collaboration/oauth/callback", s.collaborationOAuthCallback)
	mux.Handle("/mcp", s.diagnostics().http(http.HandlerFunc(mcpEndpoint)))
	mux.Handle("/plugin/mcp", s.diagnostics().http(http.HandlerFunc(mcpEndpoint)))
	mux.Handle("/tenant-plugin/mcp", s.diagnostics().http(http.HandlerFunc(mcpEndpoint)))
	mux.Handle("/self-service/mcp", s.diagnostics().http(http.HandlerFunc(mcpEndpoint)))
	mux.Handle("/pg-re8ch/mcp", s.diagnostics().http(http.HandlerFunc(mcpEndpoint)))
	mux.Handle("/doubao/mcp", s.diagnostics().http(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
		if err := rewriteReviewDemoToolCall(r); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid_request"})
			return
		}
		// Doubao's version builder discovers the declared tool schemas before a
		// user exists or can complete login. Schema discovery is public metadata;
		// every tools/call request still follows the verified X-DB token path.
		if r.Header.Get("X-DB-OPENID") == "" && r.Header.Get("X-DB-ACCESS-TOKEN") == "" && isMCPDiscoveryMethod(r) {
			r = r.WithContext(context.WithValue(r.Context(), pluginPublicationKey{}, true))
			handler := mcpRequestHandler(r, mcpHandler, modernHandler, statefulMCPHandler)
			handler.ServeHTTP(w, r)
			return
		}
		id, err := s.authenticateDoubaoMCP(r)
		if err != nil {
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "invalid_token"})
			return
		}
		// The SDK session middleware consumes the already verified Re8ch bearer;
		// the untrusted X-DB token never becomes its principal.
		r.Header.Set("Authorization", "Bearer "+id.Token)
		r = r.WithContext(context.WithValue(r.Context(), pluginPublicationKey{}, true))
		recordToolAliasUses(r.Context())
		handler := mcpRequestHandler(r, mcpHandler, modernHandler, statefulMCPHandler)
		withVerifiedMCPSession(handler).ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
	})))
	return mux
}

func (s *server) adminHandler() http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("POST /internal/dynamic-skills", s.skillAdminHTTP)
	mux.HandleFunc("POST /internal/mcp/catalog", s.mcpCatalogAdminHTTP)
	return mux
}

func muxHandlerRedirect(w http.ResponseWriter, r *http.Request, path string, mux *http.ServeMux) {
	clone := r.Clone(r.Context())
	clone.URL.Path = path
	mux.ServeHTTP(w, clone)
}

func (s *server) exchangeToken(w http.ResponseWriter, r *http.Request) {
	r.Body = http.MaxBytesReader(w, r.Body, 131072)
	if err := r.ParseForm(); err != nil {
		writeJSON(w, 400, map[string]string{"error": "invalid_request"})
		return
	}
	const grant = "urn:ietf:params:oauth:grant-type:token-exchange"
	const tokenType = "urn:ietf:params:oauth:token-type:access_token"
	if r.Form.Get("grant_type") != grant || (r.Form.Get("subject_token_type") != "" && r.Form.Get("subject_token_type") != tokenType) {
		writeJSON(w, 400, map[string]string{"error": "unsupported_grant_type"})
		return
	}
	audience := os.Getenv("RE8CH_TOOL_AUDIENCE")
	if audience == "" {
		audience = "re8ch-tenant-tool"
	}
	if r.Form.Get("audience") != audience {
		writeJSON(w, 401, map[string]string{"error": "invalid_target"})
		return
	}
	token := r.Form.Get("subject_token")
	id, err := s.authenticate(r.Context(), token, "")
	if err != nil {
		if errors.Is(err, errIdentityUnavailable) {
			writeJSON(w, 503, map[string]string{"error": "identity_unavailable"})
			return
		}
		writeJSON(w, 401, map[string]string{"error": "invalid_subject_token"})
		return
	}
	if id.Service || id.Tenant == "" || id.OrganizationRef == "" {
		writeJSON(w, 403, map[string]string{"error": "active_organization_required"})
		return
	}
	request, err := invocationTokenRequestFromForm(r.Form, id, audience)
	if err != nil {
		writeJSON(w, 400, map[string]string{"error": "invalid_request", "error_description": err.Error()})
		return
	}
	issued, err := s.issueInvocationToken(r.Context(), request)
	if err != nil {
		writeJSON(w, 503, map[string]string{"error": "token_issuer_unavailable"})
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Pragma", "no-cache")
	writeJSON(w, 200, map[string]any{"access_token": issued.Token, "issued_token_type": tokenType, "token_type": "Bearer", "expires_in": issued.ExpiresIn, "scope": strings.Join(issued.Scopes, " ")})
}

func billingHeaders(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Vary", "Origin")
	if r.Header.Get("Origin") == "https://auth.re8ch.com" {
		w.Header().Set("Access-Control-Allow-Origin", "https://auth.re8ch.com")
	}
}

func (s *server) billingHTTP(w http.ResponseWriter, r *http.Request) {
	billingHeaders(w, r)
	selected := r.Header.Get("X-RE8CH-Tenant")
	if selected == "" || selected == "admin" || !tenantName.MatchString(selected) {
		writeJSON(w, 400, map[string]string{"error": "select an organization"})
		return
	}
	header := r.Header.Get("Authorization")
	if !strings.HasPrefix(header, "Bearer ") {
		writeJSON(w, 401, map[string]string{"error": "unauthorized"})
		return
	}
	bearer := strings.TrimPrefix(header, "Bearer ")
	id, err := s.authenticate(r.Context(), bearer, selected)
	if errors.Is(err, errIdentityUnavailable) {
		writeJSON(w, 503, map[string]string{"error": "identity_unavailable"})
		return
	}
	if errors.Is(err, errInvalidToken) || id.Service {
		writeJSON(w, 401, map[string]string{"error": "unauthorized"})
		return
	}
	if err != nil {
		writeJSON(w, 403, map[string]string{"error": "organization access denied"})
		return
	}
	now := time.Now().UTC()
	start, end := now.Add(-24*time.Hour), now
	if value := r.URL.Query().Get("from"); value != "" {
		start, err = parseTime(value)
		if err != nil {
			writeJSON(w, 400, map[string]string{"error": "invalid billing window"})
			return
		}
	}
	if value := r.URL.Query().Get("to"); value != "" {
		end, err = parseTime(value)
		if err != nil {
			writeJSON(w, 400, map[string]string{"error": "invalid billing window"})
			return
		}
	}
	result, err := s.billingUsage(id.Tenant, start, end)
	if err != nil {
		writeJSON(w, 400, map[string]string{"error": "invalid billing window"})
		return
	}
	writeJSON(w, 200, result)
}

func (s *server) receiveUsageHTTP(w http.ResponseWriter, r *http.Request) {
	allowed, err := usageCollectorAuthenticated(r)
	if err != nil {
		writeJSON(w, 503, map[string]string{"error": "usage authentication unavailable"})
		return
	}
	if !allowed {
		writeJSON(w, 401, map[string]string{"error": "unauthorized"})
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 65536)
	var event map[string]any
	if err := json.NewDecoder(r.Body).Decode(&event); err != nil {
		writeJSON(w, 400, map[string]string{"error": "invalid UsageEvent"})
		return
	}
	result, err := s.receiveUsage(event)
	if err != nil {
		status := 400
		if strings.Contains(err.Error(), "different content") {
			status = 409
		}
		writeJSON(w, status, map[string]string{"error": err.Error()})
		return
	}
	status := 201
	if result["idempotentReplay"] == true {
		status = 200
	}
	writeJSON(w, status, result)
}

func (s *server) skillAdminHTTP(w http.ResponseWriter, r *http.Request) {
	secret := os.Getenv("DYNAMIC_SKILL_ADMIN_TOKEN")
	header := r.Header.Get("Authorization")
	if secret == "" || !strings.HasPrefix(header, "Bearer ") || subtle.ConstantTimeCompare([]byte(strings.TrimPrefix(header, "Bearer ")), []byte(secret)) != 1 {
		writeJSON(w, 401, map[string]string{"error": "unauthorized"})
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 50000)
	var command request
	if err := json.NewDecoder(r.Body).Decode(&command); err != nil {
		writeJSON(w, 400, map[string]string{"error": "invalid JSON"})
		return
	}
	command.Tenant = "admin"
	command.Subject = strings.TrimSpace(r.Header.Get("X-RE8CH-Admin-Subject"))
	if command.Subject == "" || len(command.Subject) > 256 {
		writeJSON(w, 400, map[string]string{"error": "admin subject required"})
		return
	}
	var result any
	var err error
	switch command.Action {
	case "pending":
		result, err = s.pending()
	case "publish":
		result, err = s.submit(command, true)
	case "review":
		result, err = s.review(command)
	case "revoke":
		result, err = s.revoke(command)
	default:
		writeJSON(w, 400, map[string]string{"error": "unknown action"})
		return
	}
	if err != nil {
		writeJSON(w, 400, map[string]string{"error": err.Error()})
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, 200, result)
}

func runTenantServer() {
	var s *server
	var err error
	catalogDSN := os.Getenv("MCP_CATALOG_DATABASE_URL")
	if strings.TrimSpace(catalogDSN) == "" {
		if os.Getenv("TENANT_MCP_HERMETIC_SQLITE") != "1" {
			log.Fatal("MCP_CATALOG_DATABASE_URL is required; PostgreSQL is the runtime state authority")
		}
		s, err = open(os.Getenv("DYNAMIC_SKILL_DB"))
		if err == nil {
			s.ledger, err = openLedger(os.Getenv("TENANT_SERVICE_DB"))
		}
		if err == nil {
			s.redemptions, err = openRedemptions(os.Getenv("DEVICE_REGISTRY_PATH"))
		}
	} else {
		catalogContext, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		catalogDB, openErr := openCatalogPostgreSQL(catalogContext, catalogDSN)
		cancel()
		err = openErr
		if err == nil {
			s = &server{
				db: runtimePostgres(catalogDB), ledger: runtimePostgres(catalogDB),
				redemptions: runtimePostgres(catalogDB), catalogAuthority: catalogDB,
				results: map[string]resultRecord{},
			}
		}
	}
	if err != nil {
		log.Fatal(err)
	}
	s.doubao, err = configuredDoubaoAuth(s.db)
	if err != nil {
		log.Fatal(err)
	}
	defer s.db.Close()
	s.toolDiagnostics, err = configuredToolDiagnostics()
	if err != nil {
		log.Print("tool diagnostics Sentry configuration invalid; local operation diagnostics remain enabled")
		s.toolDiagnostics = &toolDiagnostics{}
	}
	if s.toolDiagnostics.client != nil {
		defer s.toolDiagnostics.client.Flush(5 * time.Second)
	}
	log.Printf("tool diagnostics Sentry enabled=%t", s.toolDiagnostics.client != nil)
	defer s.ledger.Close()
	if s.catalogAuthority != nil {
		defer s.catalogAuthority.Close()
	}
	defer s.redemptions.Close()
	host := os.Getenv("LISTEN_HOST")
	if host == "" {
		host = "0.0.0.0"
	}
	port := os.Getenv("LISTEN_PORT")
	if _, err := strconv.Atoi(port); err != nil {
		port = "19448"
	}
	httpServer := &http.Server{Addr: host + ":" + port, Handler: s.handler(), ReadHeaderTimeout: 5 * time.Second}
	adminPort := os.Getenv("ADMIN_LISTEN_PORT")
	if _, err := strconv.Atoi(adminPort); err != nil {
		adminPort = "19450"
	}
	adminServer := &http.Server{Addr: host + ":" + adminPort, Handler: s.adminHandler(), ReadHeaderTimeout: 5 * time.Second}
	s.moduleRegistry()
	defer s.modules.close()
	shutdown, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	go s.watchCatalog(shutdown)
	go s.runAgentCustodyExpiry(shutdown)
	startManagedAgentNetwork(shutdown)
	failures := make(chan error, 2)
	go func() { failures <- adminServer.ListenAndServe() }()
	go func() { failures <- httpServer.ListenAndServe() }()
	select {
	case <-shutdown.Done():
	case err := <-failures:
		if !errors.Is(err, http.ErrServerClosed) {
			log.Printf("tenant listener failed: %v", err)
		}
	}
	// Shutdown both listeners together, allowing accepted mutations to finish.
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	adminDone := make(chan struct{})
	go func() { defer close(adminDone); _ = adminServer.Shutdown(ctx) }()
	if err := httpServer.Shutdown(ctx); err != nil {
		log.Printf("tenant drain deadline: %v", err)
	}
	<-adminDone
}

func (s *server) authenticatedTransports(serverFor func(*http.Request) *mcp.Server) (http.HandlerFunc, http.Handler, http.Handler, http.Handler) {
	mcpHandler := mcp.NewStreamableHTTPHandler(serverFor,
		&mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true, MaxRequestBodyBytes: 1 << 20})
	s.catalogServersOnce.Do(func() { s.catalogServers = &activeMCPServers{} })
	activeServers := s.catalogServers
	activeServers.names = s.catalogProjectionNames
	modernHandler := activeServers.handler(mcpHandler, serverFor)
	// Initialized clients retain a server session and a standalone SSE or
	// subscriptions/listen stream. That is the channel used for true dynamic
	// tools/list_changed delivery. Calls without a session remain compatible
	// with the historical stateless endpoint above.
	statefulMCPHandler := mcp.NewStreamableHTTPHandler(serverFor,
		&mcp.StreamableHTTPOptions{JSONResponse: true, MaxRequestBodyBytes: 1 << 20, SessionTimeout: 30 * time.Minute})
	mcpEndpoint := func(w http.ResponseWriter, r *http.Request) {
		isPublic := r.URL.Path == "/self-service/mcp"
		isPlugin := r.URL.Path == "/plugin/mcp" || r.URL.Path == "/tenant-plugin/mcp"
		if isPublic {
			r = r.WithContext(context.WithValue(r.Context(), publicSelfServiceKey{}, true))
		}
		if isPlugin {
			r = r.WithContext(context.WithValue(r.Context(), pluginPublicationKey{}, true))
		}
		if r.URL.Path == "/pg-re8ch/mcp" {
			r = r.WithContext(context.WithValue(r.Context(), pgRe8chPublicationKey{}, true))
		}
		header := r.Header.Get("Authorization")
		challenge := func() {
			metadata := os.Getenv("PUBLIC_RESOURCE_METADATA_URL")
			if metadata == "" {
				metadata = "https://tenant.tools.re8ch.com/.well-known/oauth-protected-resource/mcp"
			}
			if isPublic {
				metadata = "https://tools.service.re8ch.com/.well-known/oauth-protected-resource/tenant-self-service/mcp"
			}
			if r.URL.Path == "/tenant-plugin/mcp" {
				metadata = "https://tools.service.re8ch.com/.well-known/oauth-protected-resource/tenant-plugin/mcp"
			}
			if pgRe8chPublication(r.Context()) {
				metadata = os.Getenv("PG_RE8CH_RESOURCE_METADATA_URL")
				if metadata == "" {
					metadata = "https://pg-re8ch-mcp.service.re8ch.com/.well-known/oauth-protected-resource/mcp"
				}
			}
			w.Header().Set("WWW-Authenticate", `Bearer realm="`+supabaseIssuer+`", resource_metadata="`+metadata+`"`)
		}
		if !strings.HasPrefix(header, "Bearer ") {
			challenge()
			writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "invalid_token"})
			return
		}
		r.Body = http.MaxBytesReader(w, r.Body, 1<<20)
		if err := rewriteReviewDemoToolCall(r); err != nil {
			writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid_request"})
			return
		}
		id, err := s.authenticate(r.Context(), strings.TrimPrefix(header, "Bearer "), r.Header.Get("X-RE8CH-Tenant"))
		if err != nil {
			if errors.Is(err, errTenantUnassigned) {
				recordToolAliasUses(r.Context())
				mcpHandler.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
				return
			}
			if errors.Is(err, errIdentityUnavailable) {
				log.Printf("tenant MCP identity authority unavailable: %v", err)
				writeJSON(w, 503, diagnosticErrorResponse(r.Context(), "identity_unavailable"))
				return
			}
			if errors.Is(err, errInvalidToken) {
				log.Print("tenant MCP rejected bearer during GoTrue verification")
				challenge()
				writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "invalid_token"})
				return
			}
			log.Print("tenant MCP rejected verified bearer during tenant resolution")
			writeJSON(w, http.StatusForbidden, map[string]string{"error": "forbidden"})
			return
		}
		recordToolAliasUses(r.Context())
		if r.Method == http.MethodDelete && automaticMCPSessionPresence(r) {
			endMCPSessionPresence(r.Context(), id, verifiedMCPPresenceSessionRef(r, id))
		}
		handler := mcpRequestHandler(r, mcpHandler, modernHandler, statefulMCPHandler)
		withVerifiedMCPSession(handler).ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
	}
	return mcpEndpoint, mcpHandler, modernHandler, statefulMCPHandler
}
