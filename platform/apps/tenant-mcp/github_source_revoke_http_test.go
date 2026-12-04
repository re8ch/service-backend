package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
	"testing"
)

const githubSourceRevokeRequest = `{"tenantRef":"re8ch","repository":"re8ch/mobile-device-remote-operations","revision":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","purpose":"runtime-image-build","credentialRef":"credential://github-source/re8ch/0123456789abcdef0123456789abcdef","idempotencyKey":"cleanup-build-0001"}`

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
	first := call(githubSourceRevokeRequest)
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
