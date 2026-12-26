package main

import (
	"context"
	"encoding/json"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

func testCatalogModels(t *testing.T, s *server) {
	raw, err := os.ReadFile("model-gateway.openapi.json")
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err = json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	s.invocationIssuer = invocationIssuerFunc(func(ctx context.Context, r invocationTokenRequest) (issuedInvocationToken, error) {
		return issuedInvocationToken{Token: "downscoped-secret", Scopes: r.Scopes, ExpiresIn: 60, claims: &invocationClaims{
			Subject: r.Subject, OwnerOrgRef: "re8ch", ActiveOrgRef: r.ActiveOrgRef, ToolRef: r.ToolRef, BindingRef: r.BindingRef, Scopes: r.Scopes, Audience: r.Audience, JTI: "id", Expires: time.Now().Unix() + 60}}, nil
	})
	id := identity{Tenant: "re8ch", OrganizationRef: "re8ch", Subject: "member", Role: "operator", Token: "login-secret"}
	for name, o := range modelOperations {
		for _, tc := range []struct {
			token string
			want  int
		}{{"", 401}, {fixtureToken(), 403}} {
			req := httptest.NewRequest(strings.ToUpper(o.method), o.path, nil)
			req.Header.Set("X-RE8CH-Tenant", "re8ch")
			if tc.token != "" {
				req.Header.Set("Authorization", "Bearer "+tc.token)
			}
			response := httptest.NewRecorder()
			s.handler().ServeHTTP(response, req)
			if response.Code != tc.want || response.Header().Get("Cache-Control") != "no-store" {
				t.Fatalf("%s without installed Catalog: status %d, expected %d", name, response.Code, tc.want)
			}
		}
		op := object(object(object(doc["paths"])[o.path])[o.method])
		schema := map[string]any{"type": "object", "additionalProperties": false}
		var body string
		if o.method == "post" {
			schema = object(object(object(object(op["requestBody"])["content"])["application/json"])["schema"])
			body = `{"model":"research-model","messages":[{"role":"user","content":"test"}],"max_output_tokens":512}`
		}
		if op["operationId"] != name {
			t.Fatal(name)
		}
		entry := mcpCatalogEntry{Definition: mcpCatalogDefinition{ServiceName: name, Tools: []mcpCatalogTool{{InputSchema: schema}}, AudienceOrgRefs: []string{"re8ch"}, BindingRef: "binding://model", Endpoint: modelAudience + o.path}, operation: &catalogOperation{Owner: "re8ch", ToolRef: "tool://re8ch/models", Method: o.method, Audience: modelAudience, Scopes: stringSlice(op["x-re8ch-scopes"])}}
		run := func(want int, caller identity, input string, entries ...mcpCatalogEntry) {
			t.Helper()
			req := httptest.NewRequest(strings.ToUpper(o.method), o.path, strings.NewReader(input))
			req.Header.Set("Content-Type", "application/json")
			resp := httptest.NewRecorder()
			s.serveCatalogModel(resp, req, caller, entries)
			if resp.Code != want || strings.Contains(resp.Body.String(), "secret") || strings.Contains(resp.Body.String(), "test-tenant-key") || strings.Contains(resp.Body.String(), "not-approved") {
				t.Fatalf("%s: status %d, wanted %d", name, resp.Code, want)
			}
		}
		run(403, id, body)
		run(403, id, body, entry, entry)
		viewer := id
		viewer.Role = "viewer"
		run(403, viewer, body, entry)
		other := id
		other.OrganizationRef = "other"
		run(403, other, body, entry)
		if o.method == "post" {
			run(400, id, body+"{}", entry)
			run(403, id, `{"api_key":"secret"}`, entry)
		}
		run(200, id, body, entry)
		entry.operation.Scopes = []string{"admin"}
		run(403, id, body, entry)
	}
}
