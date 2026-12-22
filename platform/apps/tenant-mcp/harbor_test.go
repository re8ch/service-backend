package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestRuntimeImageOperationRoutesAndValidatesActions(t *testing.T) {
	tests := []struct {
		name      string
		args      map[string]any
		operation string
		wantError bool
	}{
		{name: "runtime_image_catalog", args: map[string]any{"action": "list_repositories"}, operation: "harbor_repository_list"},
		{name: "runtime_image_catalog", args: map[string]any{"action": "get_sbom", "repository": "app", "reference": "sha256:abc"}, operation: "harbor_sbom_get"},
		{name: "runtime_image_catalog", args: map[string]any{"action": "get_artifact", "repository": "app"}, wantError: true},
		{name: "runtime_image_manage", args: map[string]any{"action": "delete_tag", "repository": "app", "reference": "sha256:abc", "tag": "old"}, operation: "harbor_tag_delete"},
		{name: "runtime_image_manage", args: map[string]any{"action": "create_tag", "repository": "app", "reference": "sha256:abc"}, wantError: true},
		{name: "runtime_image_build", args: map[string]any{"action": "get", "operation_id": "op-1"}, operation: "harbor_build_get"},
		{name: "runtime_image_build", args: map[string]any{"action": "start"}, wantError: true},
		{name: "runtime_image_build", args: map[string]any{"action": "unknown"}, wantError: true},
	}
	for _, test := range tests {
		operation, err := runtimeImageOperation(test.name, test.args)
		if test.wantError {
			if err == nil {
				t.Errorf("%s/%v unexpectedly routed to %s", test.name, test.args, operation)
			}
			continue
		}
		if err != nil || operation != test.operation {
			t.Errorf("%s/%v = %s/%v, want %s", test.name, test.args, operation, err, test.operation)
		}
	}
}

func TestHarborPathAndSecretRedaction(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.EscapedPath() != "/api/v2.0/projects/acme/repositories/group%2Fapp/artifacts" {
			t.Errorf("unexpected Harbor path %s", r.URL.EscapedPath())
		}
		if username, password, ok := r.BasicAuth(); !ok || username != "robot" || password != "secret" {
			t.Error("Harbor credential missing")
		}
		_ = json.NewEncoder(w).Encode([]any{map[string]any{"name": "app", "secret": "credential"}})
	}))
	defer server.Close()
	client := &harborClient{base: server.URL + "/api/v2.0", username: "robot", password: "secret", http: &http.Client{Timeout: time.Second}}
	items, err := client.paged(context.Background(), "/projects/acme/repositories/group%2Fapp/artifacts")
	if err != nil || len(items) != 1 {
		t.Fatalf("Harbor page: %v %v", items, err)
	}
	if object(items[0])["secret"] != "[REDACTED]" {
		t.Fatal("Harbor secret was not redacted")
	}
}

func TestPrivateSourceCredentialIsTenantAndRepositoryBound(t *testing.T) {
	args := map[string]any{"credential_ref": "credential://harbor/acme/" + strings.Repeat("a", 32), "source_credential_ref": "credential://github-source/acme/" + strings.Repeat("b", 32), "context": "https://github.com/re8ch/private-app.git", "repository": "app", "tag": "v1", "idempotency_key": "private-build-1"}
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var payload map[string]any
		_ = json.NewDecoder(r.Body).Decode(&payload)
		if payload["sourceCredentialRef"] != args["source_credential_ref"] {
			t.Fatalf("opaque source credential was not projected: %v", payload)
		}
		_ = json.NewEncoder(w).Encode(map[string]any{"operationId": "op-private", "state": "Pending"})
	}))
	defer server.Close()
	t.Setenv("HARBOR_SUPPLY_CHAIN_URL", server.URL)
	t.Setenv("HARBOR_SUPPLY_CHAIN_TOKEN", "test-token")
	if _, err := startBuild(context.Background(), "acme", "acme", args); err != nil {
		t.Fatal(err)
	}
	args["source_credential_ref"] = "credential://github-source/other/" + strings.Repeat("b", 32)
	if _, err := startBuild(context.Background(), "acme", "acme", args); err == nil {
		t.Fatal("foreign source credential was accepted")
	}
	args["source_credential_ref"] = "credential://github-source/acme/" + strings.Repeat("b", 32)
	args["context"] = "https://example.test/private.git"
	if _, err := startBuild(context.Background(), "acme", "acme", args); err == nil {
		t.Fatal("source credential was sent to an unapproved host")
	}
}

func TestRegistryNativeOperations(t *testing.T) {
	const project = "/projects/acme"
	const repo = project + "/repositories/app"
	const artifact = repo + "/artifacts/v1"
	const builds = "/v1/tenants/acme/builds"
	tests := []struct{ tool, action, method, path string }{
		{"catalog", "get_project", "GET", project},
		{"catalog", "list_repositories", "GET", project + "/repositories"},
		{"catalog", "list_artifacts", "GET", repo + "/artifacts"},
		{"catalog", "get_artifact", "GET", artifact},
		{"catalog", "get_vulnerabilities", "GET", artifact + "/additions/vulnerabilities"},
		{"catalog", "get_sbom", "GET", artifact + "/additions/sbom"},
		{"catalog", "list_accessories", "GET", artifact + "/accessories"},
		{"catalog", "list_audit", "GET", project + "/logs"},
		{"manage", "start_scan", "POST", artifact + "/scan"},
		{"manage", "create_tag", "POST", artifact + "/tags"},
		{"manage", "delete_tag", "DELETE", artifact + "/tags/release"},
		{"build", "start", "POST", "/v1/builds"},
		{"build", "get", "GET", builds + "/op"},
		{"build", "list", "GET", builds},
		{"build", "cancel", "POST", builds + "/op/cancel"},
	}
	for _, tc := range tests {
		t.Run(tc.action, func(t *testing.T) {
			calls := 0
			endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls++
				if r.Method != tc.method || r.URL.Path != tc.path {
					t.Errorf("got %s %s", r.Method, r.URL.Path)
				}
				if tc.tool == "build" {
					if r.Header.Get("Authorization") != "Bearer worker" {
						t.Error("worker identity missing")
					}
				} else if user, _, ok := r.BasicAuth(); !ok || user != "robot" {
					t.Error("robot identity missing")
				}
				if tc.tool == "catalog" && strings.HasPrefix(tc.action, "list_") {
					w.Write([]byte("[]"))
					return
				}
				w.Write([]byte("{}"))
			}))
			defer endpoint.Close()
			t.Setenv("HARBOR_SUPPLY_CHAIN_TOKEN", "worker")
			t.Setenv("HARBOR_SUPPLY_CHAIN_URL", endpoint.URL)
			c := harborClient{endpoint.URL, "robot", "test", endpoint.Client()}
			args := map[string]any{"action": tc.action, "repository": "app", "reference": "v1", "tag": "release", "credential_ref": "test", "context": "https://github.com/acme/app", "idempotency_key": "key", "operation_id": "op"}
			name, err := runtimeImageOperation("runtime_image_"+tc.tool, args)
			if err != nil {
				t.Fatal(err)
			}
			run := func() error {
				if tc.tool == "build" && tc.action != "start" {
					_, err := new(server).callBuild(context.Background(), "acme", name, args)
					return err
				}
				_, err := c.execute(context.Background(), "acme", "acme", name, args)
				return err
			}
			if tc.method != "GET" {
				if err := run(); err != nil || calls != 0 {
					t.Fatalf("preview %v calls %d", err, calls)
				}
				args["apply"] = true
			}
			if err := run(); err != nil || calls != 1 {
				t.Fatalf("execute %v calls %d", err, calls)
			}
		})
	}
}

func TestRegistryProjectDenialIsFinal(t *testing.T) {
	endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/projects/acme" {
			t.Errorf("unexpected fallback %s", r.URL.Path)
		}
		w.WriteHeader(http.StatusForbidden)
	}))
	defer endpoint.Close()
	c := harborClient{endpoint.URL, "robot", "test", endpoint.Client()}
	if _, err := c.execute(context.Background(), "acme", "acme", "harbor_project_get", nil); err == nil {
		t.Fatal("native denial lost")
	}
}

func TestInlineImageBuild(t *testing.T) {
	args := map[string]any{"files": map[string]any{"Dockerfile": "FROM scratch"}, "repository": "p/app", "tag": "dev", "idempotency_key": "snapshot", "action": "start"}
	if op, e := runtimeImageOperation("runtime_image_build", args); e != nil || op != "harbor_build_start" {
		t.Fatal(e)
	}
	args["context"] = "https://example.org"
	if _, e := runtimeImageOperation("runtime_image_build", args); e == nil {
		t.Fatal("ambiguous source")
	}
	ref := "credential://harbor/acme/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
	item := map[string]any{"metadata": map[string]any{"generation": 1}, "spec": map[string]any{"tenantRef": "acme", "serviceClass": "registry.harbor.v1", "plan": "build-push", "lifecycle": "Requested"}, "status": map[string]any{"phase": "Ready", "observedGeneration": 1, "access": map[string]any{"credentialVerified": true, "robotCredentialRef": ref}}}
	if v, e := buildRobot("acme", "", []any{item}); e != nil || v != ref {
		t.Fatal(e)
	}
	if _, e := buildRobot("acme", "", []any{item, item}); e == nil {
		t.Fatal("multiple registries")
	}
	if _, e := buildRobot("other", "", []any{item}); e == nil {
		t.Fatal("tenant mismatch")
	}
}
