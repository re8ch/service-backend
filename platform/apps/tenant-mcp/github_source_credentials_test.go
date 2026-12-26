package main

import (
	"context"
	"crypto/rand"
	"crypto/rsa"
	"crypto/x509"
	"encoding/json"
	"encoding/pem"
	"io"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func githubSourceTestInput() githubSourceInput {
	return githubSourceInput{
		Action: "issue", Repository: "re8ch/mobile-device-remote-operations",
		Revision: strings.Repeat("a", 40), Purpose: githubSourcePurpose,
		RequestedTTLSeconds: 600, IdempotencyKey: "source-build-0001",
	}
}

func TestGitHubSourcePlanBoundaries(t *testing.T) {
	t.Setenv("GITHUB_SOURCE_REPOSITORIES", "re8ch/mobile-device-remote-operations")
	in := githubSourceTestInput()
	plan, hash, err := githubSourcePlan("re8ch", in)
	if err != nil || len(hash) != 64 || plan["revision"] != in.Revision || plan["purpose"] != githubSourcePurpose {
		t.Fatalf("invalid source plan: %v %v %v", plan, hash, err)
	}
	for name, mutate := range map[string]func(*githubSourceInput){
		"repository": func(value *githubSourceInput) { value.Repository = "re8ch/other" },
		"revision":   func(value *githubSourceInput) { value.Revision = "main" },
		"purpose":    func(value *githubSourceInput) { value.Purpose = "general-git" },
		"ttl":        func(value *githubSourceInput) { value.RequestedTTLSeconds = 601 },
	} {
		t.Run(name, func(t *testing.T) {
			bad := in
			mutate(&bad)
			if _, _, err := githubSourcePlan("re8ch", bad); err == nil {
				t.Fatal("unbound source authorization accepted")
			}
		})
	}
	if _, _, err := githubSourcePlan("other", in); err == nil {
		t.Fatal("cross-tenant source authorization accepted")
	}
}

func TestGitHubSourceToolPublishedForDiscoveryAndRe8chAdmin(t *testing.T) {
	for _, test := range []struct {
		id   identity
		want bool
	}{
		{identity{Subject: "admin", Tenant: "re8ch", Role: "admin"}, true},
		{identity{Subject: "member", Tenant: "re8ch", Role: "member"}, false},
		{identity{Subject: "admin", Tenant: "other", Role: "admin"}, false},
		{identity{Tenant: "re8ch", Role: "admin", Service: true}, true},
		{identity{Service: true}, true},
	} {
		left, right := mcp.NewInMemoryTransports()
		serverSession, err := (&server{}).skillMCP(test.id).Connect(context.Background(), left, nil)
		if err != nil {
			t.Fatal(err)
		}
		client := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "1"}, nil)
		clientSession, err := client.Connect(context.Background(), right, nil)
		if err != nil {
			t.Fatal(err)
		}
		listed, err := clientSession.ListTools(context.Background(), nil)
		if err != nil {
			t.Fatal(err)
		}
		found := false
		for _, tool := range listed.Tools {
			found = found || tool.Name == "runtime_source_credential"
		}
		if found != test.want {
			t.Fatalf("publication for %+v = %v, want %v", test.id, found, test.want)
		}
		_ = clientSession.Close()
		_ = serverSession.Close()
	}
}

func githubSourceTestKey(t *testing.T) string {
	t.Helper()
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	return string(pem.EncodeToMemory(&pem.Block{Type: "RSA PRIVATE KEY", Bytes: x509.MarshalPKCS1PrivateKey(key)}))
}

func TestGitHubSourceMintIsRepositoryAndPermissionBound(t *testing.T) {
	now := time.Date(2026, 12, 4, 12, 0, 0, 0, time.UTC)
	oldNow, oldAPI, oldHTTP := githubSourceNow, githubSourceAPI, githubSourceHTTP
	t.Cleanup(func() { githubSourceNow, githubSourceAPI, githubSourceHTTP = oldNow, oldAPI, oldHTTP })
	githubSourceNow = func() time.Time { return now }
	t.Setenv("GITHUB_SOURCE_REPOSITORIES", "re8ch/mobile-device-remote-operations")
	t.Setenv("GITHUB_SOURCE_APP_ID", "42")
	t.Setenv("GITHUB_SOURCE_PRIVATE_KEY", githubSourceTestKey(t))
	apiServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/repos/re8ch/mobile-device-remote-operations/installation" {
			_, _ = io.WriteString(w, `{"id":17,"app_id":42}`)
			return
		}
		if r.URL.Path != "/app/installations/17/access_tokens" || r.Method != http.MethodPost {
			t.Fatalf("unexpected GitHub request: %s %s", r.Method, r.URL.Path)
		}
		var body map[string]any
		if json.NewDecoder(r.Body).Decode(&body) != nil {
			t.Fatal("invalid token request body")
		}
		encoded, _ := json.Marshal(body)
		if string(encoded) != `{"permissions":{"contents":"read"},"repositories":["mobile-device-remote-operations"]}` {
			t.Fatalf("unbounded token request: %s", encoded)
		}
		_, _ = io.WriteString(w, `{"token":"fixture-secret","expires_at":"2026-12-04T13:00:00Z","permissions":{"contents":"read","metadata":"read"}}`)
	}))
	defer apiServer.Close()
	githubSourceAPI, githubSourceHTTP = apiServer.URL, apiServer.Client()
	minted, err := githubSourceMint(context.Background(), "re8ch", "re8ch/mobile-device-remote-operations", 600)
	if err != nil {
		t.Fatal(err)
	}
	if minted["expiresAt"].(time.Time) != now.Add(10*time.Minute) || asString(minted, "installationRef") != "github-installation://42/17" {
		t.Fatalf("incorrect bounded authorization: %v", minted)
	}
}

func TestGitHubSourceMintUsesBoundedGovernanceFallback(t *testing.T) {
	now := time.Date(2026, 12, 4, 12, 0, 0, 0, time.UTC)
	oldNow, oldAPI, oldHTTP := githubSourceNow, githubSourceAPI, githubSourceHTTP
	t.Cleanup(func() { githubSourceNow, githubSourceAPI, githubSourceHTTP = oldNow, oldAPI, oldHTTP })
	githubSourceNow = func() time.Time { return now }
	t.Setenv("GITHUB_SOURCE_REPOSITORIES", githubSourceGovernanceFallbackRepository)
	t.Setenv("GITHUB_SOURCE_APP_ID", "")
	t.Setenv("GITHUB_SOURCE_PRIVATE_KEY", "")
	t.Setenv("GITHUB_SOURCE_GOVERNANCE_FALLBACK_REPOSITORY", githubSourceGovernanceFallbackRepository)
	t.Setenv("GITHUB_GOVERNANCE_APP_ID", "84")
	t.Setenv("GITHUB_GOVERNANCE_PRIVATE_KEY", githubSourceTestKey(t))
	apiServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/installation") {
			_, _ = io.WriteString(w, `{"id":29,"app_id":84}`)
			return
		}
		var body map[string]any
		if r.URL.Path != "/app/installations/29/access_tokens" || r.Method != http.MethodPost || json.NewDecoder(r.Body).Decode(&body) != nil {
			t.Fatalf("unexpected fallback token request: %s %s", r.Method, r.URL.Path)
		}
		encoded, _ := json.Marshal(body)
		if string(encoded) != `{"permissions":{"contents":"read"},"repositories":["mobile-device-remote-operations"]}` {
			t.Fatalf("unbounded fallback token request: %s", encoded)
		}
		_, _ = io.WriteString(w, `{"token":"fixture-secret","expires_at":"2026-12-04T13:00:00Z","permissions":{"contents":"read","metadata":"read"}}`)
	}))
	defer apiServer.Close()
	githubSourceAPI, githubSourceHTTP = apiServer.URL, apiServer.Client()
	minted, err := githubSourceMint(context.Background(), "re8ch", githubSourceGovernanceFallbackRepository, 600)
	if err != nil {
		t.Fatal(err)
	}
	if minted["expiresAt"].(time.Time) != now.Add(10*time.Minute) || asString(minted, "installationRef") != "github-installation://84/29" {
		t.Fatalf("incorrect governance fallback authorization: %v", minted)
	}
}

func TestGitHubSourceGovernanceFallbackIsExactAndFailClosed(t *testing.T) {
	t.Setenv("GITHUB_SOURCE_APP_ID", "")
	t.Setenv("GITHUB_SOURCE_PRIVATE_KEY", "")
	t.Setenv("GITHUB_GOVERNANCE_APP_ID", "84")
	t.Setenv("GITHUB_GOVERNANCE_PRIVATE_KEY", githubSourceTestKey(t))
	for name, test := range map[string][3]string{
		"wrong tenant":     {"other", githubSourceGovernanceFallbackRepository, githubSourceGovernanceFallbackRepository},
		"wrong repository": {"re8ch", "re8ch/other", githubSourceGovernanceFallbackRepository},
		"flag absent":      {"re8ch", githubSourceGovernanceFallbackRepository, ""},
		"flag widened":     {"re8ch", githubSourceGovernanceFallbackRepository, "re8ch/other"},
	} {
		t.Run(name, func(t *testing.T) {
			t.Setenv("GITHUB_SOURCE_GOVERNANCE_FALLBACK_REPOSITORY", test[2])
			if _, _, err := githubSourceApp(test[0], test[1]); err == nil {
				t.Fatal("unsafe governance fallback accepted")
			}
		})
	}
}

func TestGitHubSourcePartialDedicatedConfigurationFailsClosed(t *testing.T) {
	t.Setenv("GITHUB_SOURCE_GOVERNANCE_FALLBACK_REPOSITORY", githubSourceGovernanceFallbackRepository)
	t.Setenv("GITHUB_GOVERNANCE_APP_ID", "84")
	t.Setenv("GITHUB_GOVERNANCE_PRIVATE_KEY", githubSourceTestKey(t))
	for name, test := range map[string][2]string{
		"missing private key": {"41", ""},
		"missing app id":      {"", githubSourceTestKey(t)},
	} {
		t.Run(name, func(t *testing.T) {
			t.Setenv("GITHUB_SOURCE_APP_ID", test[0])
			t.Setenv("GITHUB_SOURCE_PRIVATE_KEY", test[1])
			if _, _, err := githubSourceApp("re8ch", githubSourceGovernanceFallbackRepository); err == nil {
				t.Fatal("partial dedicated source App configuration fell back to governance App")
			}
		})
	}
}

func TestGitHubSourceCredentialStoresTokenButReturnsOnlyOpaqueRef(t *testing.T) {
	now := time.Date(2026, 12, 4, 12, 0, 0, 0, time.UTC)
	oldNow, oldAPI, oldHTTP, oldKube := githubSourceNow, githubSourceAPI, githubSourceHTTP, githubSourceKube
	t.Cleanup(func() {
		githubSourceNow, githubSourceAPI, githubSourceHTTP, githubSourceKube = oldNow, oldAPI, oldHTTP, oldKube
	})
	githubSourceNow = func() time.Time { return now }
	t.Setenv("GITHUB_SOURCE_REPOSITORIES", "re8ch/mobile-device-remote-operations")
	t.Setenv("GITHUB_SOURCE_APP_ID", "42")
	t.Setenv("GITHUB_SOURCE_PRIVATE_KEY", githubSourceTestKey(t))
	apiServer := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if strings.HasSuffix(r.URL.Path, "/installation") {
			_, _ = io.WriteString(w, `{"id":17,"app_id":42}`)
			return
		}
		_, _ = io.WriteString(w, `{"token":"fixture-secret","expires_at":"2026-12-04T13:00:00Z","permissions":{"contents":"read"}}`)
	}))
	defer apiServer.Close()
	githubSourceAPI, githubSourceHTTP = apiServer.URL, apiServer.Client()
	var stored map[string]any
	githubSourceKube = func(_ context.Context, method, path string, body any) (map[string]any, error) {
		if method != http.MethodPost || path != "/api/v1/namespaces/credential-broker/secrets" {
			t.Fatalf("unexpected broker request: %s %s", method, path)
		}
		stored = body.(map[string]any)
		return map[string]any{}, nil
	}
	ledger, err := openLedger(filepath.Join(t.TempDir(), "ledger.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer ledger.Close()
	if _, err := ledger.Exec(`ALTER TABLE operations ADD COLUMN actor_subject TEXT NOT NULL DEFAULT ''`); err != nil {
		t.Fatal(err)
	}
	s := &server{ledger: ledger}
	in := githubSourceTestInput()
	_, hash, err := githubSourcePlan("re8ch", in)
	if err != nil {
		t.Fatal(err)
	}
	in.Apply, in.PlanHash = true, hash
	result, err := s.githubSourceCredential(context.Background(), identity{Subject: "admin", Tenant: "re8ch", Role: "admin"}, in)
	if err != nil {
		t.Fatal(err)
	}
	encoded, _ := json.Marshal(result)
	if strings.Contains(string(encoded), "fixture-secret") || !strings.HasPrefix(asString(result, "credentialRef"), "credential://github-source/re8ch/") {
		t.Fatalf("credential escaped broker boundary: %s", encoded)
	}
	secretData, ok := stored["stringData"].(map[string]string)
	if !ok || secretData["token"] != "fixture-secret" {
		t.Fatal("broker Secret did not receive credential material")
	}
	metadata := stored["metadata"].(map[string]any)
	annotations := metadata["annotations"].(map[string]string)
	for key, want := range map[string]string{
		"credentials.re8ch.com/repository": in.Repository,
		"credentials.re8ch.com/revision":   in.Revision,
		"credentials.re8ch.com/purpose":    in.Purpose,
	} {
		if annotations[key] != want {
			t.Fatalf("Secret %s = %q", key, annotations[key])
		}
	}
	var audited string
	if err := ledger.QueryRow(`SELECT result_json FROM operations WHERE idempotency_key=?`, in.IdempotencyKey).Scan(&audited); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(audited, "fixture-secret") {
		t.Fatal("credential leaked into audit ledger")
	}
}

func TestGitHubSourceMintRejectsExpiredAndExcessiveTokens(t *testing.T) {
	now := time.Date(2026, 12, 4, 12, 0, 0, 0, time.UTC)
	oldNow, oldAPI, oldHTTP := githubSourceNow, githubSourceAPI, githubSourceHTTP
	t.Cleanup(func() { githubSourceNow, githubSourceAPI, githubSourceHTTP = oldNow, oldAPI, oldHTTP })
	githubSourceNow = func() time.Time { return now }
	t.Setenv("GITHUB_SOURCE_REPOSITORIES", "re8ch/mobile-device-remote-operations")
	t.Setenv("GITHUB_SOURCE_APP_ID", "42")
	t.Setenv("GITHUB_SOURCE_PRIVATE_KEY", githubSourceTestKey(t))
	for name, response := range map[string]string{
		"expired":   `{"token":"fixture-secret","expires_at":"2026-12-04T12:00:30Z","permissions":{"contents":"read"}}`,
		"excessive": `{"token":"fixture-secret","expires_at":"2026-12-04T13:00:00Z","permissions":{"contents":"write"}}`,
	} {
		t.Run(name, func(t *testing.T) {
			server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if strings.HasSuffix(r.URL.Path, "/installation") {
					_, _ = io.WriteString(w, `{"id":17,"app_id":42}`)
					return
				}
				_, _ = io.WriteString(w, response)
			}))
			defer server.Close()
			githubSourceAPI, githubSourceHTTP = server.URL, server.Client()
			if _, err := githubSourceMint(context.Background(), "re8ch", "re8ch/mobile-device-remote-operations", 600); err == nil {
				t.Fatal("unsafe token accepted")
			}
		})
	}
}
