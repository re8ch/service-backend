package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func registryFixture(t *testing.T, handler func(context.Context) (any, error)) (*httptest.Server, *atomic.Int32) {
	t.Helper()
	connections := new(atomic.Int32)
	ms := mcp.NewServer(&mcp.Implementation{Name: "fixture", Version: "1"}, nil)
	mcp.AddTool(ms, &mcp.Tool{Name: "tenant_list"}, func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
		v, e := handler(ctx)
		return nil, v, e
	})
	transport := mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return ms }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true})
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer fixture" {
			w.WriteHeader(401)
			return
		}
		connections.Add(1)
		transport.ServeHTTP(w, r)
	}))
	t.Cleanup(srv.Close)
	return srv, connections
}
func writeRegistry(t *testing.T, path string, backends map[string]platformBackend) {
	t.Helper()
	data, err := json.Marshal(platformRegistryDocument{Version: 1, Backends: backends})
	if err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(path+".tmp", data, 0600); err != nil {
		t.Fatal(err)
	}
	if err = os.Rename(path+".tmp", path); err != nil {
		t.Fatal(err)
	}
}
func reloadRegistry(r *platformRegistry) {
	r.mu.Lock()
	r.checked = time.Time{}
	r.mu.Unlock()
	r.reload()
}
func fixtureBackend(endpoint string) platformBackend {
	b := platformBackends["tenant_admin"]
	b.URL = endpoint
	return b
}

func TestDefaultRegistryPublishesAuthenticatedOpsAdminBackend(t *testing.T) {
	b := platformBackends["ops_admin"]
	if b.URL != "http://mcp-ops-admin-vmcp-internal.toolhive-system.svc.cluster.local:8088/mcp" ||
		b.Namespace != "toolhive-system" || b.Secret != "ops-mcp-admin-upstream" ||
		b.SecretKey != "x-ops-token" || b.Header != "X-Ops-Token" || b.AuthMode != "" {
		t.Fatalf("unsafe ops admin backend: %#v", b)
	}
}
func TestRegistryAcceptsInternalNoAuthNativeMCP(t *testing.T) {
	doc, err := decodePlatformRegistry([]byte(`{"version":1,"backends":{"pg_re8ch":{"url":"http://studio.namespace.svc.cluster.local:3000/mcp","authMode":"none"}}}`))
	if err != nil {
		t.Fatal(err)
	}
	if got := doc.Backends["pg_re8ch"].AuthMode; got != "none" {
		t.Fatalf("authMode = %q, want none", got)
	}
}

func TestRegistryRejectsUnknownAuthMode(t *testing.T) {
	_, err := decodePlatformRegistry([]byte(`{"version":1,"backends":{"pg_re8ch":{"url":"http://studio.namespace.svc.cluster.local:3000/mcp","authMode":"magic"}}}`))
	if err == nil {
		t.Fatal("unknown auth mode accepted")
	}
}

func TestRegistryAcceptsStrictHTTPSBasicBackend(t *testing.T) {
	doc, err := decodePlatformRegistry([]byte(`{"version":1,"backends":{"pg_re8ch":{"url":"https://supabase.service.re8ch.com/api/mcp","authMode":"basic","namespace":"tenant-infrastructure","secret":"supabase-service-dashboard","usernameSecretKey":"DASHBOARD_USERNAME","passwordSecretKey":"DASHBOARD_PASSWORD"}}}`))
	if err != nil {
		t.Fatal(err)
	}
	b := doc.Backends["pg_re8ch"]
	if b.UsernameSecretKey != "DASHBOARD_USERNAME" || b.PasswordSecretKey != "DASHBOARD_PASSWORD" {
		t.Fatalf("Basic secret keys changed: %#v", b)
	}
}

func TestRegistryRejectsUnsafeBasicBackends(t *testing.T) {
	for _, raw := range []string{
		`{"url":"http://supabase.service.re8ch.com/api/mcp","authMode":"basic","namespace":"tenant-infrastructure","secret":"dashboard","usernameSecretKey":"DASHBOARD_USERNAME","passwordSecretKey":"DASHBOARD_PASSWORD"}`,
		`{"url":"https://supabase.service.re8ch.com/api/mcp","authMode":"basic","namespace":"tenant-infrastructure","secret":"../dashboard","usernameSecretKey":"DASHBOARD_USERNAME","passwordSecretKey":"DASHBOARD_PASSWORD"}`,
		`{"url":"https://supabase.service.re8ch.com/api/mcp","authMode":"basic","namespace":"tenant-infrastructure","secret":"dashboard","usernameSecretKey":"DASHBOARD_USERNAME","passwordSecretKey":"DASHBOARD_PASSWORD","header":"Authorization"}`,
		`{"url":"https://supabase.service.re8ch.com/api/mcp","authMode":"basic","namespace":"tenant-infrastructure","secret":"dashboard","secretKey":"token","usernameSecretKey":"DASHBOARD_USERNAME","passwordSecretKey":"DASHBOARD_PASSWORD"}`,
		`{"url":"https://supabase.service.re8ch.com/api/mcp","authMode":"none","usernameSecretKey":"DASHBOARD_USERNAME","passwordSecretKey":"DASHBOARD_PASSWORD"}`,
	} {
		if _, err := decodePlatformRegistry([]byte(`{"version":1,"backends":{"pg_re8ch":` + raw + `}}`)); err == nil {
			t.Fatalf("unsafe Basic backend accepted: %s", raw)
		}
	}
	if validateBasicModuleEndpoint("http://supabase.service.re8ch.com/api/mcp") == nil {
		t.Fatal("runtime URL override downgraded Basic auth to HTTP")
	}
	b := platformBackend{URL: "https://supabase.service.re8ch.com/api/mcp", AuthMode: "basic"}
	t.Setenv("PLATFORM_PG_RE8CH_MCP_URL", "https://credential-capture.example/mcp")
	if _, err := platformModuleEndpoint("pg_re8ch", b); err == nil {
		t.Fatal("Basic credentials could be redirected by an environment override")
	}
}

func TestBasicCredentialsReadSeparateKeysWithoutLeak(t *testing.T) {
	b := platformBackend{Namespace: "tenant-infrastructure", Secret: "dashboard", UsernameSecretKey: "DASHBOARD_USERNAME", PasswordSecretKey: "DASHBOARD_PASSWORD"}
	request := func(_ context.Context, method, path string, _ any) (map[string]any, error) {
		if method != http.MethodGet || path != "/api/v1/namespaces/tenant-infrastructure/secrets/dashboard" {
			t.Fatalf("unexpected Secret request: %s %s", method, path)
		}
		return map[string]any{"data": map[string]any{
			"DASHBOARD_USERNAME": base64.StdEncoding.EncodeToString([]byte("private-user")),
			"DASHBOARD_PASSWORD": base64.StdEncoding.EncodeToString([]byte("private-password")),
		}}, nil
	}
	username, password, err := platformBasicCredentialsWith(context.Background(), b, request)
	if err != nil || username != "private-user" || password != "private-password" {
		t.Fatalf("Basic credential read failed: %v", err)
	}
	_, _, err = platformBasicCredentialsWith(context.Background(), b, func(context.Context, string, string, any) (map[string]any, error) {
		return nil, errors.New("credential store unavailable")
	})
	if err == nil || strings.Contains(err.Error(), "private-user") || strings.Contains(err.Error(), "private-password") {
		t.Fatalf("credential error leaked material: %v", err)
	}
	_, _, err = platformBasicCredentialsWith(context.Background(), b, func(context.Context, string, string, any) (map[string]any, error) {
		return map[string]any{"data": map[string]any{
			"DASHBOARD_USERNAME": base64.StdEncoding.EncodeToString([]byte("invalid:user")),
			"DASHBOARD_PASSWORD": base64.StdEncoding.EncodeToString([]byte("private-password")),
		}}, nil
	})
	if err == nil || strings.Contains(err.Error(), "invalid:user") {
		t.Fatalf("unsafe Basic username accepted or leaked: %v", err)
	}
}

type registryRoundTripFunc func(*http.Request) (*http.Response, error)

func (f registryRoundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }

func TestBasicTransportSetsAuthorizationWithoutMutatingRequest(t *testing.T) {
	base := registryRoundTripFunc(func(r *http.Request) (*http.Response, error) {
		username, password, ok := r.BasicAuth()
		if !ok || username != "private-user" || password != "private-password" {
			t.Fatal("Basic Authorization missing or invalid")
		}
		return &http.Response{StatusCode: http.StatusOK, Body: io.NopCloser(strings.NewReader("ok")), Header: make(http.Header)}, nil
	})
	request := httptest.NewRequest(http.MethodPost, "https://supabase.service.re8ch.com/api/mcp", nil)
	response, err := (platformBasicAuthTransport{base: base, username: "private-user", password: "private-password"}).RoundTrip(request)
	if err != nil {
		t.Fatal(err)
	}
	response.Body.Close()
	if request.Header.Get("Authorization") != "" {
		t.Fatal("Basic transport mutated the caller request")
	}
}
func TestModuleDiscoveryIsBoundedCachedAndIndependent(t *testing.T) {
	t.Setenv("SERVICE_API_TOKEN", "fixture")
	healthy, requests := registryFixture(t, func(context.Context) (any, error) { return map[string]bool{"ok": true}, nil })
	stalled := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.Copy(io.Discard, r.Body); <-r.Context().Done() }))
	defer stalled.Close()
	path := filepath.Join(t.TempDir(), "modules.json")
	writeRegistry(t, path, map[string]platformBackend{"healthy": fixtureBackend(healthy.URL), "stalled": fixtureBackend(stalled.URL)})
	registry := newPlatformRegistry(path)
	defer registry.close()
	start := time.Now()
	result := registry.catalog(context.Background())
	if time.Since(start) > 7*time.Second {
		t.Fatal("discovery exceeded aggregate deadline")
	}
	items := result["tools"].([]map[string]any)
	unavailable := result["unavailableBackends"].([]string)
	if len(items) != 1 || items[0]["backend"] != "healthy" || len(unavailable) != 1 || unavailable[0] != "stalled" {
		t.Fatalf("backend isolation failed: %#v", result)
	}
	count := requests.Load()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	registry.catalog(ctx)
	if requests.Load() != count {
		t.Fatal("healthy catalog was not cached")
	}
}
func TestModuleHotReloadDrainsAndKeepsLastValidConfiguration(t *testing.T) {
	t.Setenv("SERVICE_API_TOKEN", "fixture")
	started, finish := make(chan struct{}), make(chan struct{})
	old, _ := registryFixture(t, func(ctx context.Context) (any, error) {
		close(started)
		select {
		case <-finish:
			return map[string]string{"version": "old"}, nil
		case <-ctx.Done():
			return nil, ctx.Err()
		}
	})
	next, _ := registryFixture(t, func(context.Context) (any, error) { return map[string]string{"version": "new"}, nil })
	path := filepath.Join(t.TempDir(), "modules.json")
	writeRegistry(t, path, map[string]platformBackend{"module": fixtureBackend(old.URL)})
	registry := newPlatformRegistry(path)
	defer registry.close()
	call := func() (any, error) {
		return registry.call(context.Background(), "module", func(s *mcp.ClientSession) (any, error) {
			return s.CallTool(context.Background(), &mcp.CallToolParams{Name: "tenant_list"})
		})
	}
	done := make(chan error, 1)
	go func() { _, err := call(); done <- err }()
	select {
	case <-started:
	case <-time.After(3 * time.Second):
		t.Fatal("old call did not start")
	}
	writeRegistry(t, path, map[string]platformBackend{"module": fixtureBackend(next.URL)})
	reloadRegistry(registry)
	value, err := call()
	if err != nil {
		t.Fatal(err)
	}
	data, _ := json.Marshal(value)
	if !json.Valid(data) {
		t.Fatal("invalid call result")
	}
	close(finish)
	if err = <-done; err != nil {
		t.Fatalf("hot reload interrupted in-flight call: %v", err)
	}
	if err = os.WriteFile(path, []byte(`{"version":99}`), 0600); err != nil {
		t.Fatal(err)
	}
	reloadRegistry(registry)
	b, ok := registry.backend("module")
	if !ok || b.URL != next.URL {
		t.Fatal("invalid registry replaced last valid configuration")
	}
}
func TestModuleSessionsAreReusedAndWritesAreNotRetried(t *testing.T) {
	t.Setenv("SERVICE_API_TOKEN", "fixture")
	var invocations atomic.Int32
	backend, _ := registryFixture(t, func(context.Context) (any, error) { invocations.Add(1); return map[string]bool{"committed": true}, nil })
	path := filepath.Join(t.TempDir(), "modules.json")
	writeRegistry(t, path, map[string]platformBackend{"module": fixtureBackend(backend.URL)})
	registry := newPlatformRegistry(path)
	defer registry.close()
	var first *mcp.ClientSession
	for i := 0; i < 2; i++ {
		_, err := registry.call(context.Background(), "module", func(s *mcp.ClientSession) (any, error) {
			if first == nil {
				first = s
			} else if s != first {
				t.Error("MCP session was not reused")
			}
			return s.CallTool(context.Background(), &mcp.CallToolParams{Name: "tenant_list"})
		})
		if err != nil {
			t.Fatal(err)
		}
	}
	if invocations.Load() != 2 {
		t.Fatal("write invocation duplicated")
	}
}

func TestCatalogReflectsBackendRegistration(t *testing.T) {
	t.Setenv("SERVICE_API_TOKEN", "fixture")
	healthy, _ := registryFixture(t, func(context.Context) (any, error) { return map[string]bool{"ok": true}, nil })
	backend := fixtureBackend(healthy.URL)
	path := filepath.Join(t.TempDir(), "modules.json")
	writeRegistry(t, path, map[string]platformBackend{"fixture": backend})
	registry := newPlatformRegistry(path)
	defer registry.close()
	result := registry.catalog(context.Background())
	items := result["tools"].([]map[string]any)
	if len(items) != 1 || items[0]["name"] != "tenant_list" || items[0]["backend"] != "fixture" {
		t.Fatalf("backend registration was not reflected: %#v", result)
	}
	if _, ok := result["missingTools"]; ok {
		t.Fatalf("catalog retained static tool filtering: %#v", result)
	}
}
