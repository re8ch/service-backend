package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestReservedNamespaceRejectsSystemAndPlatformNames(t *testing.T) {
	for _, reserved := range []string{"default", "kube-system", "kube-public", "kube-node-lease", "kube-anything", "re8ch-default"} {
		if !reservedNamespace(reserved) {
			t.Fatalf("reserved namespace %q was allowed", reserved)
		}
	}
	for _, allowed := range []string{"re8ch-acme-app", "acme-default", "personal-neo-sandbox", "team-storage"} {
		if reservedNamespace(allowed) {
			t.Fatalf("tenant namespace %q was treated as reserved", allowed)
		}
	}
}

func TestNamespaceOwnedByTenantRejectsForeignAndSystemNamespaces(t *testing.T) {
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/v1/namespaces" {
			t.Fatalf("unexpected control path: %s", r.URL.Path)
		}
		writeJSON(w, 200, map[string]any{"items": []any{
			map[string]any{"spec": map[string]any{"tenantRef": "acme", "namespaceName": "acme-pending", "operation": "EnsurePresent"}, "status": map[string]any{"phase": "Pending"}},
			map[string]any{"spec": map[string]any{"tenantRef": "other", "namespaceName": "other-default", "operation": "EnsurePresent"}, "status": map[string]any{"phase": "Ready"}},
		}})
	}))
	defer control.Close()
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "claim-secret")

	// A tenant may delete its own namespace even before it is Ready.
	if err := namespaceOwnedByTenant(context.Background(), "acme", "acme-pending"); err != nil {
		t.Fatalf("tenant was blocked from its own pending namespace: %v", err)
	}
	// A namespace owned by another tenant must be rejected.
	if err := namespaceOwnedByTenant(context.Background(), "acme", "other-default"); err == nil || !strings.Contains(err.Error(), "owned by the authenticated tenant") {
		t.Fatalf("foreign namespace was accepted for deletion: %v", err)
	}
	// A system namespace the control plane does not attribute to the tenant must be rejected.
	if err := namespaceOwnedByTenant(context.Background(), "acme", "kube-system"); err == nil {
		t.Fatalf("system namespace was accepted for deletion")
	}
}
