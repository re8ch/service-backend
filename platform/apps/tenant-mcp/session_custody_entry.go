//go:build sessioncustody

package main

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"os"
	"os/signal"
	"strings"
	"syscall"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func custodyRoutes(s *server, authenticate func(context.Context, string, string) (identity, error)) http.Handler {
	mux := http.NewServeMux()
	mux.HandleFunc("GET /livez", func(w http.ResponseWriter, r *http.Request) { w.WriteHeader(http.StatusNoContent) })
	mux.HandleFunc("GET /readyz", func(w http.ResponseWriter, r *http.Request) {
		ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
		defer cancel()
		if _, err := liveCustodyInstances(ctx); err != nil {
			w.WriteHeader(http.StatusServiceUnavailable)
			return
		}
		w.WriteHeader(http.StatusNoContent)
	})
	mux.HandleFunc("POST /internal/agent-session-custody", s.agentSessionCustodyHTTP)
	ms := mcp.NewServer(&mcp.Implementation{Name: "session-custody", Version: "1.0.0"}, nil)
	ms.AddReceivingMiddleware(verifiedMCPSessionIdentity)
	mcp.AddTool(ms, &mcp.Tool{Name: "platform_agent_session_bootstrap", Description: "Preview or approve an ordinary Agent one-time-link bootstrap, renew or revoke. Requires a human platform administrator. Returns receipts only."}, func(ctx context.Context, _ *mcp.CallToolRequest, in agentCustodyTarget) (*mcp.CallToolResult, any, error) {
		id, err := platformIdentity(ctx)
		if err != nil || id.Tenant != "admin" || id.Token == "" || managedAdminAgentSubjects[id.Subject] || managedAdminAgentSubjects[in.UserID] || in.LoginMethod != "one-time-link" || (in.Action != "" && in.Action != "renew" && in.Action != "revoke") {
			return nil, nil, errors.New("ordinary managed session required")
		}
		return ordinarySessionBootstrap(ctx, id, in)
	})
	transport := withVerifiedMCPSession(mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true, MaxRequestBodyBytes: 48000}))
	mux.HandleFunc("POST /mcp", func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Cache-Control", "no-store")
		token, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
		if !ok || token == "" {
			w.WriteHeader(401)
			return
		}
		id, err := authenticate(r.Context(), token, "")
		if err != nil || id.Subject == "" || id.Service || id.Tenant != "admin" || !id.PlatformAdmin || managedAdminAgentSubjects[id.Subject] {
			w.WriteHeader(403)
			return
		}
		id.Token = token
		transport.ServeHTTP(w, r.WithContext(context.WithValue(r.Context(), identityKey{}, id)))
	})
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		mux.ServeHTTP(w, r.WithContext(independentEnrollment(r.Context())))
	})
}

func main() {
	if os.Getenv("CUSTODY_EXCLUSIONS_SOURCE") == "tenant-api" {
		ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		err := loadLegacyInventory(ctx)
		cancel()
		if err != nil {
			log.Fatal("cannot load legacy inventory")
		}
	}
	var targets []agentCustodyBoundary
	if json.Unmarshal([]byte(os.Getenv("AGENT_SESSION_CUSTODY_TARGETS")), &targets) != nil || !validLegacyExclusions(targets) || os.Getenv("TENANT_CONTROL_URL") == "" || os.Getenv("TENANT_CLAIM_SERVICE_TOKEN") == "" || (os.Getenv("SUPABASE_USER_URL") == "" && os.Getenv("PLATFORM_SESSION_URL") == "") {
		log.Fatal("missing identity or custody configuration")
	}
	s := &server{}
	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGTERM, syscall.SIGINT)
	defer stop()
	srv := &http.Server{Addr: ":19448", Handler: custodyRoutes(s, s.authenticate), ReadHeaderTimeout: 5 * time.Second, ReadTimeout: 15 * time.Second, WriteTimeout: 110 * time.Second, IdleTimeout: 30 * time.Second}
	go s.runAgentCustodyExpiry(independentEnrollment(ctx))
	done := make(chan struct{})
	go func() {
		<-ctx.Done()
		shutdown, cancel := context.WithTimeout(context.Background(), 110*time.Second)
		defer cancel()
		_ = srv.Shutdown(shutdown)
		close(done)
	}()
	if err := srv.ListenAndServe(); !errors.Is(err, http.ErrServerClosed) {
		log.Fatal(err)
	}
	<-done
}

func validLegacyExclusions(targets []agentCustodyBoundary) bool {
	seen := map[string]bool{}
	for _, b := range targets {
		t := b.Target
		if !organizationUser.MatchString(t.UID) || seen[t.UID] || !organizationUser.MatchString(t.UserID) || t.Email == "" || t.SandboxID == "" {
			return false
		}
		seen[t.UID] = true
	}
	return len(seen) > 0
}

// Read only the existing writer's exclusion inventory. Never persist its
// Deployment or copy unrelated environment values to the receiver.
func loadLegacyInventory(ctx context.Context) error {
	const key = "AGENT_SESSION_CUSTODY_TARGETS"
	bad := errors.New("legacy inventory unavailable")
	d, err := agentCustodyKube(ctx, http.MethodGet, "/apis/apps/v1/namespaces/tenant-infrastructure/deployments/tenant-api", nil)
	if err != nil || object(d["metadata"])["deletionTimestamp"] != nil {
		return bad
	}
	pod := object(object(object(d["spec"])["template"])["spec"])
	var found string
	for _, raw := range slice(pod["containers"]) {
		c := object(raw)
		if c["name"] != "runtime" {
			continue
		}
		for _, v := range slice(c["env"]) {
			e := object(v)
			if e["name"] != key {
				continue
			}
			var targets []agentCustodyBoundary
			value := asString(e, "value")
			if found != "" || e["valueFrom"] != nil || json.Unmarshal([]byte(value), &targets) != nil || !validLegacyExclusions(targets) {
				return bad
			}
			found = value
		}
	}
	if found == "" {
		return bad
	}
	return os.Setenv(key, found)
}
