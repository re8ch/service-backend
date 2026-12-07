package main

import (
	"context"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func machineGrafanaFixture() map[string]any {
	return map[string]any{
		"metadata": map[string]any{"uid": "owned-instance", "generation": float64(2)},
		"spec":     map[string]any{"tenantRef": "acme", "serviceClass": "observability.grafana.v1", "lifecycle": "Requested"},
		"status": map[string]any{"phase": "Ready", "observedGeneration": float64(2), "access": map[string]any{
			"organizationId": float64(14), "authentication": "service-account", "apiRole": "Viewer", "serviceAccountId": float64(22),
			"apiCredentialRef": "credential://grafana/acme/0123456789abcdef0123456789abcdef",
		}},
	}
}

func TestGrafanaMachineBindingRequiresCurrentOwnedIdentity(t *testing.T) {
	reference := "credential://grafana/acme/0123456789abcdef0123456789abcdef"
	uid, account, err := providerGrafanaMachineIdentity("acme", []any{machineGrafanaFixture()}, 14, reference)
	if err != nil || uid != "owned-instance" || account != 22 {
		t.Fatalf("valid machine binding rejected: %s %d %v", uid, account, err)
	}
	for _, test := range []struct {
		name   string
		change func(map[string]any)
	}{
		{"other owner", func(i map[string]any) { object(i["spec"])["tenantRef"] = "other" }},
		{"suspended", func(i map[string]any) { object(i["spec"])["lifecycle"] = "Suspended" }},
		{"stale generation", func(i map[string]any) { object(i["status"])["observedGeneration"] = float64(1) }},
		{"missing custody owner", func(i map[string]any) { object(i["metadata"])["uid"] = "" }},
		{"wrong auth", func(i map[string]any) { object(object(i["status"])["access"])["authentication"] = "human" }},
		{"elevated role", func(i map[string]any) { object(object(i["status"])["access"])["apiRole"] = "Admin" }},
		{"missing account", func(i map[string]any) { object(object(i["status"])["access"])["serviceAccountId"] = float64(0) }},
	} {
		t.Run(test.name, func(t *testing.T) {
			i := machineGrafanaFixture()
			test.change(i)
			if _, _, err := providerGrafanaMachineIdentity("acme", []any{i}, 14, reference); err == nil {
				t.Fatal("invalid machine identity accepted")
			}
		})
	}
}

func TestGrafanaMachineBindingCannotReachAdminCredentialPath(t *testing.T) {
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, map[string]any{"items": []any{machineGrafanaFixture()}})
	}))
	defer control.Close()
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "synthetic-control-token")
	t.Setenv("GRAFANA_ADMIN_USERNAME", "must-not-use")
	t.Setenv("GRAFANA_ADMIN_PASSWORD", "must-not-use")
	if _, err := providerGrafana(context.Background(), "acme", true); err == nil || !strings.Contains(err.Error(), "read-only") {
		t.Fatalf("machine binding reached admin path: %v", err)
	}
}
