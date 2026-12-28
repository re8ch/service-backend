package main

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func ptr[T any](v T) *T { return &v }

func (e *exposures) mcpServer(id identity) *mcp.Server {
	ms := mcp.NewServer(&mcp.Implementation{Name: "re8ch-public-exposure", Version: "0.1.0"}, nil)
	mcp.AddTool(ms, &mcp.Tool{Name: "public_address_list",
		Description: "List your organization's public HTTPS addresses in all its namespaces, whether the gateway serves each one, and the quota.",
		Annotations: &mcp.ToolAnnotations{ReadOnlyHint: true, OpenWorldHint: ptr(false)}},
		func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
			value, err := e.list(ctx, id)
			return nil, value, err
		})
	mcp.AddTool(ms, &mcp.Tool{Name: "public_address_publish",
		Description: "Preview, create or update a public HTTPS address for a ClusterIP Service of your organization. Anyone on the internet can open it. Apply requires the exact planHash of the preview and the operator or admin role.",
		Annotations: &mcp.ToolAnnotations{DestructiveHint: ptr(true), IdempotentHint: true, OpenWorldHint: ptr(true)}},
		func(ctx context.Context, _ *mcp.CallToolRequest, in publishInput) (*mcp.CallToolResult, any, error) {
			value, err := e.publish(ctx, id, in)
			return nil, value, err
		})
	mcp.AddTool(ms, &mcp.Tool{Name: "public_address_withdraw",
		Description: "Preview or remove one public HTTPS address of your organization. The Service keeps running. Apply requires the exact planHash of the preview and the operator or admin role.",
		Annotations: &mcp.ToolAnnotations{DestructiveHint: ptr(true), OpenWorldHint: ptr(true)}},
		func(ctx context.Context, _ *mcp.CallToolRequest, in withdrawInput) (*mcp.CallToolResult, any, error) {
			value, err := e.withdraw(ctx, id, in)
			return nil, value, err
		})
	return ms
}

type identityKey struct{}

func (e *exposures) handler(publicResource string, authority *identityAuthority) http.Handler {
	mux := http.NewServeMux()
	// Each stateless request builds its server only after a fresh identity check.
	transport := mcp.NewStreamableHTTPHandler(func(r *http.Request) *mcp.Server {
		id, _ := r.Context().Value(identityKey{}).(identity)
		return e.mcpServer(id)
	}, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true, MaxRequestBodyBytes: 64 << 10})
	mux.HandleFunc("/mcp", func(w http.ResponseWriter, r *http.Request) {
		bearer, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		if !ok || bearer == "" || len(bearer) > 16384 {
			challenge(w, publicResource)
			return
		}
		id, err := authority.authenticate(r.Context(), bearer)
		if errors.Is(err, errIdentityUnavailable) {
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "identity_authority_unavailable"})
			return
		}
		if err != nil {
			challenge(w, publicResource)
			return
		}
		w.Header().Set("Cache-Control", "no-store")
		transport.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
	})
	mux.HandleFunc("GET /.well-known/oauth-protected-resource/mcp", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]any{"resource": publicResource, "authorization_servers": []string{pgIdentityIssuer}, "bearer_methods_supported": []string{"header"}})
	})
	mux.HandleFunc("GET /livez", func(w http.ResponseWriter, _ *http.Request) { w.WriteHeader(http.StatusNoContent) })
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithTimeout(r.Context(), 2*time.Second)
		defer cancel()
		if _, err := e.kube.list(ctx, routeAPI+"/httproutes?limit=1"); err != nil {
			writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "kubernetes_unavailable"})
			return
		}
		w.WriteHeader(http.StatusNoContent)
	})
	return mux
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func challenge(w http.ResponseWriter, publicResource string) {
	w.Header().Set("WWW-Authenticate", `Bearer resource_metadata="`+strings.TrimSuffix(publicResource, "/mcp")+`/.well-known/oauth-protected-resource/mcp"`)
	writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "authenticated_user_required"})
}

func main() {
	resource := os.Getenv("PUBLIC_MCP_URL")
	if u, err := url.Parse(resource); err != nil || u.Scheme != "https" || u.Host == "" || u.Path != "/mcp" || u.RawQuery != "" || u.Fragment != "" || u.User != nil {
		log.Fatal("PUBLIC_MCP_URL must be the reviewed HTTPS MCP resource")
	}
	limits, err := parseLimits(os.Getenv("PUBLIC_ENDPOINT_LIMITS"))
	if err != nil {
		log.Fatal(err)
	}
	authority, err := newIdentityAuthority(os.Getenv("SUPABASE_USER_URL"), os.Getenv("IDENTITY_CONTEXTS_URL"))
	if err != nil {
		log.Fatal(err)
	}
	kube, err := inClusterKube()
	if err != nil {
		log.Fatal(err)
	}
	server := &http.Server{Addr: ":8080", Handler: (&exposures{kube: kube, limits: limits}).handler(resource, authority), ReadHeaderTimeout: 5 * time.Second, IdleTimeout: 60 * time.Second}
	if err := server.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
}
