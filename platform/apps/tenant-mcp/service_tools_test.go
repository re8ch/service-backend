package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestServiceCatalogOnlyAdvertisesLiveProvisioners(t *testing.T) {
	catalog, err := serviceCatalog()
	if err != nil {
		t.Fatal(err)
	}
	for _, tenant := range []string{"admin", "re8ch", "artchais"} {
		services := liveServiceOnly(catalog, tenant)
		seen := map[string]bool{}
		for _, service := range services {
			name := asString(service, "serviceClass")
			if !providerBacked[name] {
				t.Fatalf("intent-only service %s advertised to %s", name, tenant)
			}
			seen[name] = true
		}
		if seen["network.among-clusters.v1"] != (tenant == "artchais") {
			t.Fatalf("tenant-specific service leaked or disappeared for %s: %v", tenant, seen)
		}
		if !seen["registry.harbor.v1"] || !seen["observability.grafana.v1"] || !seen["application.ledger.v1"] {
			t.Fatalf("live provider services missing for %s: %v", tenant, seen)
		}
		for _, serviceClass := range []string{"ai.model-gateway.v1", "collaboration.stalwart.v1", "sandbox.runtime.v1"} {
			if !seen[serviceClass] {
				t.Fatalf("provider control service %s missing for %s: %v", serviceClass, tenant, seen)
			}
		}
		if seen["integration.github.enterprise-governance.v1"] != (tenant == "admin") {
			t.Fatalf("Admin-only GitHub governance service leaked or disappeared for %s: %v", tenant, seen)
		}
	}
	if err := noLiveServiceProvisioner("storage.volume.v1"); err == nil || !strings.Contains(err.Error(), "tenant_claim_plan") {
		t.Fatalf("volume did not direct the caller to its live claim interface: %v", err)
	}
	if err := noLiveServiceProvisioner("database.postgresql.shared.v1"); err == nil || !strings.Contains(err.Error(), "no live provisioner") {
		t.Fatalf("unprovisioned database was not rejected: %v", err)
	}
	granted := activeGrantedServices(liveServiceOnly(catalog, "re8ch"), []map[string]any{
		{"consumableRef": "registry.harbor.v1", "lifecycle": "Active"},
		{"consumableRef": "observability.grafana.v1", "lifecycle": "Suspended"},
		{"consumableRef": "database.postgresql.shared.v1", "lifecycle": "Active"},
	})
	if len(granted) != 2 || asString(granted[0], "serviceClass") != "database.postgresql.shared.v1" || asString(granted[1], "serviceClass") != "registry.harbor.v1" {
		t.Fatalf("catalog ignored tenant grants or provider backing: %v", granted)
	}
}

func TestStalwartSelfServiceBindsVerifiedCallerIdentity(t *testing.T) {
	const subject = "11111111-1111-4111-8111-111111111111"
	var planned map[string]any
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/v1/capabilities":
			writeJSON(w, http.StatusOK, map[string]any{"tenantRef": "re8ch", "grants": []any{map[string]any{
				"consumableRef": "collaboration.stalwart.v1", "roleRef": "operator", "lifecycle": "Active",
			}}})
		case "/v1/services/plan":
			if err := json.NewDecoder(r.Body).Decode(&planned); err != nil {
				t.Fatal(err)
			}
			writeJSON(w, http.StatusOK, map[string]any{"decision": "preview"})
		default:
			t.Fatalf("unexpected control path: %s", r.URL.Path)
		}
	}))
	defer control.Close()
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "claim-secret")

	inputSpec := map[string]any{
		"serviceClass": "collaboration.stalwart.v1", "planRef": "member",
		"parameters": map[string]any{"storageGiB": float64(5), "retentionClass": "standard"},
	}
	_, err := (&server{}).callService(context.Background(), identity{
		Tenant: "re8ch", Subject: subject, Role: "operator",
	}, "service_instance_plan", map[string]any{"name": "my-collaboration", "spec": inputSpec})
	if err != nil {
		t.Fatal(err)
	}
	parameters := object(object(planned["spec"])["parameters"])
	if parameters["identityUserRef"] != subject {
		t.Fatalf("verified caller was not bound to the Stalwart plan: %v", planned)
	}
	if _, leaked := object(inputSpec["parameters"])["identityUserRef"]; leaked {
		t.Fatal("caller input was mutated while binding the verified identity")
	}
}

func TestStalwartOperatorExplicitMemberIdentityIsPreserved(t *testing.T) {
	explicit := "22222222-2222-4222-8222-222222222222"
	spec, err := bindStalwartSelfIdentity(identity{Subject: "11111111-1111-4111-8111-111111111111"}, map[string]any{
		"serviceClass": "collaboration.stalwart.v1",
		"parameters":   map[string]any{"identityUserRef": explicit},
	})
	if err != nil {
		t.Fatal(err)
	}
	if object(spec["parameters"])["identityUserRef"] != explicit {
		t.Fatal("explicit organization member identity was replaced")
	}
}

func TestAgentProviderBindingsExposeOnlyOpaqueReferences(t *testing.T) {
	instance := func(class, phase, access string) any {
		return map[string]any{
			"metadata": map[string]any{"name": strings.ReplaceAll(class, ".", "-"), "uid": "uid-" + class, "generation": float64(1)},
			"spec":     map[string]any{"tenantRef": "re8ch", "serviceClass": class, "lifecycle": "Requested"},
			"status":   map[string]any{"phase": phase, "observedGeneration": float64(1), "access": map[string]any{"accessRef": access}},
		}
	}
	items := []any{
		instance("ai.model-gateway.v1", "Ready", "credential://litellm/re8ch/key"),
		instance("collaboration.stalwart.v1", "AuthorizationRequired", "account://stalwart/re8ch/account"),
		instance("sandbox.runtime.v1", "Ready", "capability://cubesandbox/re8ch/runtime"),
		instance("ai.model-gateway.v1", "Ready", "credential://litellm/other/cross-tenant"),
	}
	got := providerBindings(items, "re8ch", "")
	if len(got) != 3 {
		t.Fatalf("agent provider bindings were not safely projected: %v", got)
	}
	for _, binding := range got {
		if binding["credentialMaterialReturned"] != false || binding["accessRef"] == "" {
			t.Fatalf("provider binding exposed credential material: %v", binding)
		}
	}
}

func TestProviderBindingsOnlyExposeCurrentOwnedOpaqueAccess(t *testing.T) {
	instance := func(tenant, phase, credential string, observed float64) any {
		return map[string]any{
			"metadata": map[string]any{"name": "registry", "uid": "uid-1", "generation": float64(2)},
			"spec":     map[string]any{"tenantRef": tenant, "serviceClass": "registry.harbor.v1"},
			"status":   map[string]any{"phase": phase, "observedGeneration": observed, "humanCredentialRef": credential},
		}
	}
	items := []any{
		instance("acme", "Ready", "credential://harbor/acme/opaque", 2),
		instance("other", "Ready", "credential://harbor/other/opaque", 2),
		instance("acme", "Suspended", "credential://harbor/acme/stale", 2),
		instance("acme", "Ready", "credential://harbor/acme/unreconciled", 1),
		instance("acme", "Ready", "credential://harbor/other/cross-tenant", 2),
	}
	bindings := providerBindings(items, "acme", "service://acme/registry")
	if len(bindings) != 1 || bindings[0]["accessRef"] != "credential://harbor/acme/opaque" || bindings[0]["revocable"] != false {
		t.Fatalf("provider binding projection was unsafe: %v", bindings)
	}
	if len(providerBindings(items, "acme", "service://acme/unrelated")) != 0 {
		t.Fatal("resource filter was ignored")
	}
	ledger := map[string]any{
		"metadata": map[string]any{"name": "ledger", "uid": "uid-ledger", "generation": float64(1)},
		"spec":     map[string]any{"tenantRef": "admin", "serviceClass": "application.ledger.v1"},
		"status": map[string]any{"phase": "Ready", "observedGeneration": float64(1),
			"access": map[string]any{"endpointRef": "https://cn.ledger.re8ch.com"}},
	}
	ledgerBindings := providerBindings([]any{ledger}, "admin", "service://admin/ledger")
	if len(ledgerBindings) != 1 || ledgerBindings[0]["bindingType"] != "endpoint:oauth" ||
		ledgerBindings[0]["endpointRef"] != "https://cn.ledger.re8ch.com" {
		t.Fatalf("Ledger endpoint binding was not projected: %v", ledgerBindings)
	}

	machine := map[string]any{
		"metadata": map[string]any{"name": "build-registry", "uid": "uid-2", "generation": float64(3)},
		"spec":     map[string]any{"tenantRef": "acme", "serviceClass": "registry.harbor.v1"},
		"status": map[string]any{
			"phase": "Ready", "observedGeneration": float64(3),
			"access": map[string]any{"robotCredentialRef": "credential://harbor/acme/machine"},
		},
	}
	machineBindings := providerBindings([]any{machine}, "acme", "service://acme/build-registry")
	if len(machineBindings) != 1 || machineBindings[0]["accessRef"] != "credential://harbor/acme/machine" {
		t.Fatalf("machine Harbor credential was not projected: %v", machineBindings)
	}

	github := map[string]any{
		"metadata": map[string]any{"name": "github-enterprise-governance", "uid": "uid-github", "generation": float64(1)},
		"spec":     map[string]any{"tenantRef": "admin", "serviceClass": "integration.github.enterprise-governance.v1"},
		"status": map[string]any{"phase": "Ready", "observedGeneration": float64(1), "access": map[string]any{
			"accessRef": "capability://github-enterprise-governance/admin/default",
		}},
	}
	githubBindings := providerBindings([]any{github}, "admin", "service://admin/github-enterprise-governance")
	if len(githubBindings) != 1 || githubBindings[0]["accessRef"] != "capability://github-enterprise-governance/admin/default" || githubBindings[0]["credentialMaterialReturned"] != false {
		t.Fatalf("GitHub governance binding exposed an unsafe contract: %v", githubBindings)
	}
	if len(providerBindings([]any{github}, "re8ch", "")) != 0 {
		t.Fatal("admin GitHub governance binding leaked to a tenant")
	}
}

func TestNormalizedServiceSpecAcceptsCatalogPlanName(t *testing.T) {
	spec, err := normalizedServiceSpec(map[string]any{"serviceClass": "registry.harbor.v1", "plan": "build-push"})
	if err != nil || spec["planRef"] != "build-push" || spec["plan"] != nil {
		t.Fatalf("catalog plan was not normalized: spec=%v err=%v", spec, err)
	}
	if _, err = normalizedServiceSpec(map[string]any{"plan": "pull", "planRef": "build-push"}); err == nil {
		t.Fatal("conflicting plan fields were accepted")
	}
}

func TestProviderBindingsProjectOAuthWebIdentityBesideBrokerCredential(t *testing.T) {
	item := map[string]any{
		"metadata": map[string]any{"name": "registry", "uid": "uid-oauth", "generation": float64(1)},
		"spec":     map[string]any{"tenantRef": "acme", "serviceClass": "registry.harbor.v1"},
		"status": map[string]any{"phase": "Ready", "observedGeneration": float64(1),
			"humanCredentialRef": "credential://harbor/acme/opaque",
			"access": map[string]any{"webIdentity": map[string]any{
				"issuer":     "https://db-rw.re8ch.com/auth/v1",
				"subjectRef": "identity://pg-identity/11111111-1111-4111-8111-111111111111",
			}}},
	}
	bindings := providerBindings([]any{item}, "acme", "service://acme/registry")
	if len(bindings) != 2 || bindings[0]["bindingType"] != "access:broker-reference" ||
		bindings[1]["bindingType"] != "identity:oauth-web" ||
		bindings[1]["identityRef"] != "identity://pg-identity/11111111-1111-4111-8111-111111111111" ||
		bindings[1]["state"] != "Declared" || bindings[1]["runtimeVerified"] != false ||
		bindings[1]["credentialMaterialReturned"] != false {
		t.Fatalf("OAuth web identity binding was not safely projected: %v", bindings)
	}
	item["status"].(map[string]any)["access"].(map[string]any)["webIdentity"].(map[string]any)["issuer"] = "https://attacker.invalid"
	bindings = providerBindings([]any{item}, "acme", "")
	if len(bindings) != 1 {
		t.Fatalf("untrusted OAuth issuer was projected: %v", bindings)
	}
}

func TestPostgreSQLProviderBindingsRespectAuthorityOwnership(t *testing.T) {
	instance := func(tenant, name, access string) any {
		return map[string]any{
			"metadata": map[string]any{"name": name, "uid": "uid-" + tenant + "-" + name, "generation": float64(1)},
			"spec":     map[string]any{"tenantRef": tenant, "serviceClass": "database.postgresql.shared.v1"},
			"status": map[string]any{"phase": "Ready", "observedGeneration": float64(1),
				"access": map[string]any{"accessRef": access}},
		}
	}
	items := []any{
		instance("re8ch", "pg-re8ch", "capability://supabase-mcp/re8ch/pg-re8ch"),
		instance("re8ch", "pg-identity", "capability://supabase-mcp/re8ch/pg-identity"),
		instance("admin", "pg-identity", "capability://supabase-mcp/admin/pg-identity"),
		instance("admin", "pg-billing", "capability://supabase-mcp/admin/pg-billing"),
		instance("admin", "pg-re8ch", "capability://supabase-mcp/admin/pg-re8ch"),
	}
	if got := providerBindings(items, "re8ch", ""); len(got) != 1 || got[0]["resourceRef"] != "service://re8ch/pg-re8ch" {
		t.Fatalf("re8ch PostgreSQL authority binding was not isolated: %v", got)
	}
	if got := providerBindings(items, "admin", ""); len(got) != 2 {
		t.Fatalf("Admin PostgreSQL logical authority bindings were not isolated: %v", got)
	}
}

func TestSandboxBindingsRejectStaleOrInvalidatedAccess(t *testing.T) {
	for _, mode := range []string{"legacy-ready", "failed", "suspended", "deleted", "unobserved-generation", "desired-suspend", "invalidated", "provider-unknown"} {
		t.Run(mode, func(t *testing.T) {
			access := map[string]any{"accessRef": "capability://cubesandbox/re8ch/runtime", "providerSandboxId": "retained"}
			meta := map[string]any{"name": "sandbox", "uid": "uid-sandbox", "generation": float64(2)}
			spec := map[string]any{"tenantRef": "re8ch", "serviceClass": "sandbox.runtime.v1", "lifecycle": "Requested"}
			status := map[string]any{"phase": "Ready", "observedGeneration": float64(2), "access": access}
			v := map[string]any{"metadata": meta, "spec": spec, "status": status}
			switch mode {
			case "failed":
				status["phase"] = "Failed"
			case "suspended":
				status["phase"] = "Suspended"
			case "deleted":
				status["phase"] = "Deleted"
			case "unobserved-generation":
				status["observedGeneration"] = float64(1)
			case "desired-suspend":
				spec["lifecycle"] = "Suspended"
			case "invalidated":
				access["consumable"] = false
			case "provider-unknown":
				access["providerState"] = "unknown"
			}
			want := mode == "legacy-ready"
			if sandboxAccessReady(v) != want || (len(providerBindings([]any{v}, "re8ch", "")) == 1) != want {
				t.Fatalf("unexpected consumption decision: %v", v)
			}
		})
	}
}

func TestSandboxObservationGenerationUsesIntegerValue(t *testing.T) {
	for _, tc := range []struct {
		wanted, observed any
		ready            bool
	}{
		{int(2), float64(2), true}, {int64(2), int(2), true},
		{float64(2), float64(1), false}, {float64(2), 2.5, false},
		{float64(2), "2", false}, {float64(2), nil, false},
	} {
		v := map[string]any{"metadata": map[string]any{"generation": tc.wanted},
			"spec":   map[string]any{"lifecycle": "Requested"},
			"status": map[string]any{"phase": "Ready", "observedGeneration": tc.observed}}
		if sandboxAccessReady(v) != tc.ready {
			t.Fatalf("generation mismatch: %#v", tc)
		}
	}
}

func TestHarborPullRobotRef(t *testing.T) {
	build := "credential://harbor/acme/" + strings.Repeat("a", 32)
	pull := "credential://harbor/acme/" + strings.Repeat("b", 32)
	for _, test := range []struct {
		name, plan, robot, pullRef string
		verified, pullVerified     bool
		want                       string
	}{
		{"dedicated pull", "pull", pull, "", true, false, pull},
		{"unverified dedicated pull", "pull", pull, "", false, false, ""},
		{"build with distinct pull robot", "build-push", build, pull, true, true, pull},
		{"missing pull robot", "build-push", build, "", true, true, ""},
		{"failed verification", "build-push", build, pull, true, false, ""},
		{"same robot", "build-push", build, build, true, true, ""},
		{"foreign robot", "build-push", build, strings.Replace(pull, "acme", "other", 1), true, true, ""},
		{"human plan", "project-admin", build, pull, true, true, ""},
	} {
		t.Run(test.name, func(t *testing.T) {
			access := map[string]any{"robotCredentialRef": test.robot, "pullRobotCredentialRef": test.pullRef,
				"credentialVerified": test.verified, "pullCredentialVerified": test.pullVerified, "project": "acme"}
			status := map[string]any{"phase": "Ready", "observedGeneration": 2, "access": access}
			instance := map[string]any{"metadata": map[string]any{"generation": 2},
				"spec": map[string]any{"serviceClass": "registry.harbor.v1", "tenantRef": "acme", "plan": test.plan,
					"lifecycle": "Requested", "parameters": map[string]any{"project": "acme"}}, "status": status}
			if got, err := harborPullRobotRef("acme", instance); got != test.want || (err == nil) != (test.want != "") {
				t.Fatalf("unexpected pull selection %q, %v", got, err)
			}
			status["observedGeneration"] = 1
			if _, err := harborPullRobotRef("acme", instance); err == nil {
				t.Fatal("accepted stale robot")
			}
		})
	}
}

func TestServiceRoleOnlyFromVerifiedTenant(t *testing.T) {
	server := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		json.NewEncoder(w).Encode(map[string]string{"role": r.Header.Get("X-Tenant-Resolved-Role")})
	}))
	defer server.Close()
	t.Setenv("TENANT_CONTROL_URL", server.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test")
	for _, id := range []identity{{Tenant: "re8ch", Subject: "a", Role: "admin"}, {Tenant: "re8ch", Subject: "b", Role: "operator"}, {Tenant: "other", Subject: "a", Role: "admin"}, {Tenant: "re8ch", Subject: "a", Role: "admin", Service: true}, {}} {
		ctx := context.WithValue(context.Background(), identityKey{}, id)
		for _, path := range []string{"/v1/services", "/v1/services/plan", "/v1/services/ledger/lifecycle"} {
			got, err := controlRequestBody(ctx, "re8ch", path, map[string]any{"role": "admin"})
			want := ""
			if id.Tenant == "re8ch" && id.Role == "admin" && !id.Service {
				want = "admin"
			}
			if err != nil || got["role"] != want {
				t.Fatalf("%s: got %v, want %q, error %v", path, got, want, err)
			}
		}
	}
}
