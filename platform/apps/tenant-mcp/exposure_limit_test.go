package main

import (
	"context"
	"io"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestTenantPublicEndpointLimit(t *testing.T) {
	for name, test := range map[string]struct {
		body string
		want int
		fail bool
	}{
		"older controller":  {`{"tenantRef":"re8ch","grants":[]}`, defaultTenantPublicEndpoints, false},
		"reviewed limit":    {`{"tenantRef":"re8ch","grants":[],"limits":{"maxPublicEndpoints":12}}`, 12, false},
		"zero":              {`{"tenantRef":"re8ch","limits":{"maxPublicEndpoints":0}}`, 0, true},
		"above the ceiling": {`{"tenantRef":"re8ch","limits":{"maxPublicEndpoints":51}}`, 0, true},
		"wrong type":        {`{"tenantRef":"re8ch","limits":{"maxPublicEndpoints":"12"}}`, 0, true},
		"another tenant":    {`{"tenantRef":"artchais","limits":{"maxPublicEndpoints":12}}`, 0, true},
	} {
		t.Run(name, func(t *testing.T) {
			control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("X-Tenant-Ref") != "re8ch" {
					t.Errorf("unexpected tenant %q", r.Header.Get("X-Tenant-Ref"))
				}
				_, _ = io.WriteString(w, test.body)
			}))
			defer control.Close()
			t.Setenv("TENANT_CONTROL_URL", control.URL)
			t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "claim-secret")

			got, err := tenantPublicEndpointLimit(context.Background(), "re8ch")
			if (err != nil) != test.fail || got != test.want {
				t.Fatalf("limit = %d, %v", got, err)
			}
			state := selfServiceCapabilitiesFromState(identity{Tenant: "re8ch", Role: "admin"}, map[string]any{}, nil)
			if err := publishPublicEndpointLimit(context.Background(), "re8ch", state); (err != nil) != test.fail {
				t.Fatalf("publish error = %v", err)
			}
			for _, capability := range state["capabilities"].([]map[string]any) {
				if !test.fail && capability["id"] == "exposure" && capability["maxPublicEndpoints"] != test.want {
					t.Fatalf("published %v, want %d", capability["maxPublicEndpoints"], test.want)
				}
			}
		})
	}
}
