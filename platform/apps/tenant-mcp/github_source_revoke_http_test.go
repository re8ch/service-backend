package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
)

const githubSourceRevokeRequest = `{"tenantRef":"re8ch","repository":"re8ch/mobile-device-remote-operations","revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","purpose":"runtime-image-build","credentialRef":"credential://github-source/re8ch/0123456789abcdef0123456789abcdef","idempotencyKey":"cleanup-build-0001"}`

func githubSourceCleanupReviewer(t *testing.T, handler http.HandlerFunc) {
	t.Helper()
	api := httptest.NewServer(handler)
	t.Cleanup(api.Close)
	old := githubSourceCleanupKubeClient
	githubSourceCleanupKubeClient = func() (*http.Client, string, string, error) {
		return api.Client(), api.URL, "reviewer-service-token", nil
	}
	t.Cleanup(func() { githubSourceCleanupKubeClient = old })
}

func TestGitHubSourceCleanupWorkloadIdentityFailsClosed(t *testing.T) {
	for _, scenario := range []struct {
		name, username, audience string
		authenticated            bool
		status                   int
		body                     string
		want                     int
	}{
		{"valid", githubSourceCleanupClient, githubSourceCleanupAudience, true, 201, "", 400},
		{"wrong-sa", "system:serviceaccount:other:harbor-supply-chain", githubSourceCleanupAudience, true, 201, "", 401},
		{"wrong-audience", githubSourceCleanupClient, "other", true, 201, "", 401},
		{"expired", githubSourceCleanupClient, githubSourceCleanupAudience, false, 201, "", 401},
		{"review-denied", "", "", false, 403, "", 503},
		{"review-down", "", "", false, 503, "", 503},
		{"invalid-review", "", "", false, 201, "not json", 503},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			t.Setenv("SOURCE_CREDENTIAL_REVOKE_CLIENT", githubSourceCleanupClient)
			t.Setenv("SOURCE_CREDENTIAL_REVOKE_TOKEN", "legacy-token")
			githubSourceCleanupReviewer(t, func(w http.ResponseWriter, r *http.Request) {
				var input struct {
					Spec struct {
						Token     string   `json:"token"`
						Audiences []string `json:"audiences"`
					} `json:"spec"`
				}
				if err := json.NewDecoder(r.Body).Decode(&input); err != nil {
					t.Fatal(err)
				}
				if r.Method != http.MethodPost || r.URL.Path != "/apis/authentication.k8s.io/v1/tokenreviews" || r.Header.Get("Authorization") != "Bearer reviewer-service-token" || input.Spec.Token != "legacy-token" || len(input.Spec.Audiences) != 1 || input.Spec.Audiences[0] != githubSourceCleanupAudience {
					t.Errorf("incorrect TokenReview binding")
				}
				w.WriteHeader(scenario.status)
				if scenario.body != "" {
					_, _ = w.Write([]byte(scenario.body))
					return
				}
				_ = json.NewEncoder(w).Encode(map[string]any{"status": map[string]any{"authenticated": scenario.authenticated, "user": map[string]any{"username": scenario.username}, "audiences": []string{scenario.audience}}})
			})
			r := httptest.NewRequest(http.MethodPost, "/internal/source-credentials/revoke", strings.NewReader(`{}`))
			r.Header.Set("Authorization", "Bearer legacy-token")
			w := httptest.NewRecorder()
			githubSourceRevokeTestServer(t).githubSourceRevokeHTTP(w, r)
			if w.Code != scenario.want {
				t.Fatalf("got %d want %d: %s", w.Code, scenario.want, w.Body.String())
			}
		})
	}
}

func TestGitHubSourceCleanupReviewerClientFailure(t *testing.T) {
	t.Setenv("SOURCE_CREDENTIAL_REVOKE_CLIENT", githubSourceCleanupClient)
	old := githubSourceCleanupKubeClient
	githubSourceCleanupKubeClient = func() (*http.Client, string, string, error) { return nil, "", "", errors.New("unavailable") }
	t.Cleanup(func() { githubSourceCleanupKubeClient = old })
	r := httptest.NewRequest(http.MethodPost, "/internal/source-credentials/revoke", strings.NewReader(githubSourceRevokeRequest))
	r.Header.Set("Authorization", "Bearer fixture-workload")
	w := httptest.NewRecorder()
	githubSourceRevokeTestServer(t).githubSourceRevokeHTTP(w, r)
	if w.Code != 503 {
		t.Fatalf("review failure did not fail closed: %d", w.Code)
	}
}

func githubSourceRevokeTestServer(t *testing.T) *server {
	t.Helper()
	ledger, err := openLedger(filepath.Join(t.TempDir(), "ledger.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { ledger.Close() })
	return &server{ledger: ledger}
}

func TestGitHubSourceRevokeHTTPRequiresDedicatedServiceCredential(t *testing.T) {
	t.Setenv("SOURCE_CREDENTIAL_REVOKE_TOKEN", "dedicated-service-token")
	t.Setenv("GITHUB_SOURCE_REPOSITORIES", "re8ch/mobile-device-remote-operations")
	oldKube := githubSourceKube
	t.Cleanup(func() { githubSourceKube = oldKube })
	calls := 0
	githubSourceKube = func(context.Context, string, string, any) (map[string]any, error) {
		calls++
		return nil, nil
	}
	for _, authorization := range []string{"", "Bearer wrong-token"} {
		req := httptest.NewRequest(http.MethodPost, "/internal/source-credentials/revoke", strings.NewReader(githubSourceRevokeRequest))
		req.Header.Set("Authorization", authorization)
		response := httptest.NewRecorder()
		githubSourceRevokeTestServer(t).githubSourceRevokeHTTP(response, req)
		if response.Code != http.StatusUnauthorized || calls != 0 {
			t.Fatalf("unauthorized cleanup reached broker: status=%d calls=%d", response.Code, calls)
		}
	}
}

func TestGitHubSourceRevokeHTTPIsBoundAuditedAndIdempotent(t *testing.T) {
	t.Setenv("SOURCE_CREDENTIAL_REVOKE_CLIENT", githubSourceCleanupClient)
	githubSourceCleanupReviewer(t, func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{"status": map[string]any{"authenticated": true, "user": map[string]any{"username": githubSourceCleanupClient}, "audiences": []string{githubSourceCleanupAudience}}})
	})
	t.Setenv("SOURCE_CREDENTIAL_REVOKE_TOKEN", "dedicated-service-token")
	t.Setenv("GITHUB_SOURCE_REPOSITORIES", "re8ch/mobile-device-remote-operations")
	oldKube, oldAPI, oldHTTP := githubSourceKube, githubSourceAPI, githubSourceHTTP
	t.Cleanup(func() { githubSourceKube, githubSourceAPI, githubSourceHTTP = oldKube, oldAPI, oldHTTP })
	events := []string{}
	githubAPI := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodDelete || r.URL.Path != "/installation/token" || r.Header.Get("Authorization") != "Bearer fixture-secret" {
			t.Fatalf("unexpected GitHub revoke request: %s %s", r.Method, r.URL.Path)
		}
		events = append(events, "provider-revoke")
		w.WriteHeader(http.StatusNoContent)
	}))
	defer githubAPI.Close()
	githubSourceAPI, githubSourceHTTP = githubAPI.URL, githubAPI.Client()
	githubSourceKube = func(_ context.Context, method, path string, _ any) (map[string]any, error) {
		switch method {
		case http.MethodGet:
			events = append(events, "broker-read")
			return map[string]any{
				"metadata": map[string]any{
					"labels": map[string]any{
						"credentials.re8ch.com/provider": "github-source",
						"credentials.re8ch.com/tenant":   "re8ch",
						"credentials.re8ch.com/type":     "installation-token",
						"credentials.re8ch.com/purpose":  githubSourcePurpose,
					},
					"annotations": map[string]any{
						"credentials.re8ch.com/repository":          "re8ch/mobile-device-remote-operations",
						"credentials.re8ch.com/revision":            strings.Repeat("a", 40),
						"credentials.re8ch.com/purpose":             githubSourcePurpose,
						"credentials.re8ch.com/granted-permissions": "contents:read,metadata:read",
						"credentials.re8ch.com/installation-ref":    "github-installation://42/17",
						"credentials.re8ch.com/expires-at":          "2026-12-04T13:00:00Z",
						"credentials.re8ch.com/revocation-state":    "active",
					},
				},
				"data": map[string]any{"token": base64.StdEncoding.EncodeToString([]byte("fixture-secret"))},
			}, nil
		case http.MethodDelete:
			events = append(events, "broker-delete")
			if path != "/api/v1/namespaces/credential-broker/secrets/github-source-0123456789abcdef0123456789abcdef" {
				t.Fatalf("unexpected broker path: %s", path)
			}
			return map[string]any{}, nil
		default:
			t.Fatalf("unexpected broker method: %s", method)
		}
		return nil, nil
	}
	s := githubSourceRevokeTestServer(t)
	call := func(body string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, "/internal/source-credentials/revoke", strings.NewReader(body))
		req.Header.Set("Authorization", "Bearer dedicated-service-token")
		response := httptest.NewRecorder()
		s.githubSourceRevokeHTTP(response, req)
		return response
	}
	// The producer commits before the connection drops; retry must use its receipt.
	finished := make(chan *httptest.ResponseRecorder, 1)
	endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		first := httptest.NewRecorder()
		s.githubSourceRevokeHTTP(first, r)
		finished <- first
		connection, _, err := w.(http.Hijacker).Hijack()
		if err != nil {
			t.Error(err)
			return
		}
		_ = connection.Close()
	}))
	defer endpoint.Close()
	request, _ := http.NewRequest(http.MethodPost, endpoint.URL, strings.NewReader(githubSourceRevokeRequest))
	request.Header.Set("Authorization", "Bearer dedicated-service-token")
	if response, err := endpoint.Client().Do(request); err == nil {
		response.Body.Close()
		t.Fatal("expected lost HTTP acknowledgement")
	}
	first := <-finished
	if first.Code != http.StatusOK || strings.Contains(first.Body.String(), "fixture-secret") {
		t.Fatalf("unsafe cleanup response: status=%d body=%s", first.Code, first.Body.String())
	}
	if strings.Join(events, ",") != "broker-read,provider-revoke,broker-delete" {
		t.Fatalf("unsafe cleanup order: %v", events)
	}
	second := call(githubSourceRevokeRequest)
	if second.Code != http.StatusOK || len(events) != 3 || !strings.Contains(second.Body.String(), `"idempotentReplay":true`) {
		t.Fatalf("cleanup replay mutated providers: status=%d events=%v body=%s", second.Code, events, second.Body.String())
	}
	var audit string
	if err := s.ledger.QueryRow(`SELECT result_json FROM operations WHERE idempotency_key='cleanup-build-0001'`).Scan(&audit); err != nil {
		t.Fatal(err)
	}
	if strings.Contains(audit, "fixture-secret") || !strings.Contains(audit, `"actorRef":"service://harbor-supply-chain"`) {
		t.Fatalf("unsafe cleanup audit: %s", audit)
	}
}

func TestGitHubSourceRevokeHTTPDeniesBindingMismatchRawTokenAndIdempotencyReuse(t *testing.T) {
	t.Setenv("SOURCE_CREDENTIAL_REVOKE_TOKEN", "dedicated-service-token")
	t.Setenv("GITHUB_SOURCE_REPOSITORIES", "re8ch/mobile-device-remote-operations")
	oldKube, oldAPI, oldHTTP := githubSourceKube, githubSourceAPI, githubSourceHTTP
	t.Cleanup(func() { githubSourceKube, githubSourceAPI, githubSourceHTTP = oldKube, oldAPI, oldHTTP })
	calls := 0
	githubSourceKube = func(context.Context, string, string, any) (map[string]any, error) {
		calls++
		return nil, nil
	}
	s := githubSourceRevokeTestServer(t)
	call := func(body string) *httptest.ResponseRecorder {
		req := httptest.NewRequest(http.MethodPost, "/internal/source-credentials/revoke", strings.NewReader(body))
		req.Header.Set("Authorization", "Bearer dedicated-service-token")
		response := httptest.NewRecorder()
		s.githubSourceRevokeHTTP(response, req)
		return response
	}
	for _, body := range []string{
		strings.Replace(githubSourceRevokeRequest, `"tenantRef":"re8ch"`, `"tenantRef":"other"`, 1),
		strings.Replace(githubSourceRevokeRequest, `"repository":"re8ch/mobile-device-remote-operations"`, `"repository":"re8ch/other"`, 1),
		strings.TrimSuffix(githubSourceRevokeRequest, "}") + `,"rawToken":"forbidden"}`,
	} {
		if response := call(body); response.Code != http.StatusBadRequest {
			t.Fatalf("unsafe request accepted: %d %s", response.Code, response.Body.String())
		}
	}
	if calls != 0 {
		t.Fatalf("denied request reached broker %d times", calls)
	}
	plan := map[string]any{"tenantRef": "re8ch", "action": "revoke", "repository": "re8ch/mobile-device-remote-operations", "revision": strings.Repeat("b", 40), "purpose": githubSourcePurpose, "credentialRef": "credential://github-source/re8ch/0123456789abcdef0123456789abcdef"}
	hash, _ := canonicalHash(plan)
	result, _ := json.Marshal(map[string]any{"credentialRef": plan["credentialRef"]})
	planJSON, _ := canonicalJSON(plan)
	if _, err := s.ledger.Exec(`INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,?,?)`, "op_fixture", "re8ch", plan["credentialRef"], "github_source_credential_revoke", "cleanup-build-0001", hash, nil, string(planJSON), string(result), stamp()); err != nil {
		t.Fatal(err)
	}
	response := call(githubSourceRevokeRequest)
	if response.Code != http.StatusConflict || calls != 0 {
		t.Fatalf("idempotency reuse accepted: status=%d calls=%d body=%s", response.Code, calls, response.Body.String())
	}
}

func TestGitHubSourceCleanupConfigurationAndHeadersFailClosed(t *testing.T) {
	for _, scenario := range []struct{ name, configured, header string }{
		{"wrong-configured-client", "system:serviceaccount:other:harbor-supply-chain", "Bearer legacy-token"},
		{"missing-header", githubSourceCleanupClient, ""},
		{"empty-token", githubSourceCleanupClient, "Bearer "},
		{"wrong-scheme", githubSourceCleanupClient, "Basic legacy-token"},
		{"oversized-token", githubSourceCleanupClient, "Bearer " + strings.Repeat("x", 16385)},
	} {
		t.Run(scenario.name, func(t *testing.T) {
			t.Setenv("SOURCE_CREDENTIAL_REVOKE_CLIENT", scenario.configured)
			t.Setenv("SOURCE_CREDENTIAL_REVOKE_TOKEN", "legacy-token")
			githubSourceCleanupReviewer(t, func(w http.ResponseWriter, r *http.Request) {
				t.Error("invalid identity configuration/header reached TokenReview")
				w.WriteHeader(http.StatusInternalServerError)
			})
			request := httptest.NewRequest(http.MethodPost, "/internal/source-credentials/revoke", strings.NewReader(githubSourceRevokeRequest))
			request.Header.Set("Authorization", scenario.header)
			response := httptest.NewRecorder()
			githubSourceRevokeTestServer(t).githubSourceRevokeHTTP(response, request)
			if response.Code != http.StatusUnauthorized || strings.Contains(response.Body.String(), "legacy-token") {
				t.Fatalf("unsafe auth response: %d %s", response.Code, response.Body.String())
			}
		})
	}
}

func TestGitHubSourceCleanupReviewerNetworkFailure(t *testing.T) {
	t.Setenv("SOURCE_CREDENTIAL_REVOKE_CLIENT", githubSourceCleanupClient)
	api := httptest.NewServer(http.HandlerFunc(func(http.ResponseWriter, *http.Request) {}))
	api.Close()
	old := githubSourceCleanupKubeClient
	githubSourceCleanupKubeClient = func() (*http.Client, string, string, error) {
		return api.Client(), api.URL, "reviewer-service-token", nil
	}
	t.Cleanup(func() { githubSourceCleanupKubeClient = old })
	request := httptest.NewRequest(http.MethodPost, "/internal/source-credentials/revoke", strings.NewReader(githubSourceRevokeRequest))
	request.Header.Set("Authorization", "Bearer fixture-workload")
	response := httptest.NewRecorder()
	githubSourceRevokeTestServer(t).githubSourceRevokeHTTP(response, request)
	if response.Code != http.StatusServiceUnavailable || strings.Contains(response.Body.String(), "fixture-workload") {
		t.Fatalf("unsafe network failure: %d %s", response.Code, response.Body.String())
	}
}
