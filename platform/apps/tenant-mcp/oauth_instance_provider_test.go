package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

const instanceOAuthID = "4b21d13d-c8b3-47a9-a71a-7eeb12998db9"

func oauthInstanceFixture() map[string]any {
	return map[string]any{"metadata": map[string]any{"name": "console-app", "uid": "instance-uid"},
		"spec":   map[string]any{"tenantRef": "re8ch", "serviceClass": oauthInstanceClass, "planRef": "public-pkce"},
		"status": map[string]any{"phase": "Ready", "access": map[string]any{"clientRef": instanceOAuthID}}}
}

func TestOAuthInstanceBoundPlanApplyReplayAndDenials(t *testing.T) {
	lifecycle, owner, active, clientType, redirect := "active", "re8ch", "re8ch", "public", "https://app.example/callback"
	mutations := 0
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer human-token" {
			t.Errorf("lost human bearer")
		}
		switch r.URL.Path {
		case "/rpc/my_tenant_runtime_contexts":
			writeJSON(w, 200, []map[string]any{{"tenant_ref": active, "is_active": true}})
		case "/rpc/my_oauth_applications":
			writeJSON(w, 200, []map[string]any{{"application_id": instanceOAuthID, "owner_org_ref": owner, "lifecycle": lifecycle, "client_type": clientType, "pkce_required": true, "redirect_uris": []string{redirect}, "name": "console", "client_uri": "https://app.example", "client_secret": "must-not-leak"}})
		case "/rpc/set_oauth_application_lifecycle":
			var in map[string]any
			json.NewDecoder(r.Body).Decode(&in)
			if len(in) != 2 || in["p_application_id"] != instanceOAuthID {
				t.Errorf("unbound mutation %#v", in)
			}
			mutations++
			lifecycle = in["p_lifecycle"].(string)
			writeJSON(w, 200, map[string]any{"applicationId": instanceOAuthID, "ownerOrgRef": owner, "lifecycle": lifecycle})
		default:
			t.Errorf("unexpected RPC %s", r.URL.Path)
			http.NotFound(w, r)
		}
	}))
	defer upstream.Close()
	old := openOAuthHTTPClient
	openOAuthHTTPClient = upstream.Client()
	t.Cleanup(func() { openOAuthHTTPClient = old })
	t.Setenv("OPEN_OAUTH_URL", upstream.URL)
	t.Setenv("IDENTITY_REST_URL", upstream.URL)
	// identityRPC has its own transport; install the fixture CA without weakening TLS.
	oldTransport := http.DefaultTransport
	http.DefaultTransport = upstream.Client().Transport
	t.Cleanup(func() { http.DefaultTransport = oldTransport })
	id := identity{Subject: "actor", Tenant: "re8ch", OrganizationRef: "re8ch", Role: "admin", Token: "human-token"}
	ctx := context.WithValue(context.Background(), identityKey{}, id)
	instance := oauthInstanceFixture()
	s := &server{}
	in := serviceInstanceInvokeInput{ResourceRef: "service://re8ch/console-app", BindingRef: "binding://re8ch/provider/instance-uid", Operation: "application.describe"}
	describe, err := s.oauthInstanceInvoke(ctx, id, in, instance)
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(describe)
	if strings.Contains(string(raw), "must-not-leak") {
		t.Fatal("secret escaped metadata")
	}
	caps, err := s.oauthInstanceCapabilities(ctx, id, serviceInstanceCapabilitiesInput{ResourceRef: in.ResourceRef, BindingRef: in.BindingRef}, instance)
	if err != nil || len(caps.(map[string]any)["operations"].([]map[string]any)) != 2 {
		t.Fatalf("capabilities %v %v", caps, err)
	}
	for _, fault := range []string{"binding", "resource", "owner", "active", "confidential", "loopback", "arguments", "operation", "clientRef", "not-ready"} {
		bad := in
		switch fault {
		case "binding":
			bad.BindingRef = "binding://re8ch/provider/other"
		case "resource":
			bad.ResourceRef = "service://re8ch/other-app"
		case "owner":
			owner = "other"
		case "active":
			active = "other"
		case "confidential":
			clientType = "confidential"
		case "loopback":
			redirect = "http://127.0.0.1:43821/callback"
		case "arguments":
			bad.Arguments = map[string]any{"applicationId": "other"}
		case "operation":
			bad.Operation = "create_oauth_application"
		case "clientRef":
			object(object(instance["status"])["access"])["clientRef"] = "credential://wrong"
		case "not-ready":
			object(instance["status"])["phase"] = "Pending"
		}
		if _, e := s.oauthInstanceInvoke(ctx, id, bad, instance); e == nil {
			t.Errorf("accepted %s", fault)
		}
		owner, active, clientType, redirect = "re8ch", "re8ch", "public", "https://app.example/callback"
		instance = oauthInstanceFixture()
	}
	if mutations != 0 {
		t.Fatal("read/denial path mutated")
	}
	in.Operation = "application.lifecycle.set"
	in.Arguments = map[string]any{"lifecycle": "suspended", "idempotencyKey": "instance-change-1"}
	plan, err := s.oauthInstanceInvoke(ctx, id, in, instance)
	if err != nil {
		t.Fatal(err)
	}
	in.Arguments["planHash"] = plan.(map[string]any)["planHash"]
	in.Arguments["apply"] = true
	// The same application in a different instance must not reuse this preview.
	second := oauthInstanceFixture()
	object(second["metadata"])["name"] = "second-app"
	object(second["metadata"])["uid"] = "second-uid"
	crossed := in
	crossed.ResourceRef = "service://re8ch/second-app"
	crossed.BindingRef = "binding://re8ch/provider/second-uid"
	if _, e := s.oauthInstanceInvoke(ctx, id, crossed, second); e == nil || mutations != 0 {
		t.Fatal("accepted cross-instance plan")
	}
	for i := 0; i < 2; i++ {
		result, e := s.oauthInstanceInvoke(ctx, id, in, instance)
		if e != nil || result.(map[string]any)["applied"] != true {
			t.Fatalf("apply/replay %v %v", result, e)
		}
	}
	if mutations != 2 || lifecycle != "suspended" {
		t.Fatalf("mutations=%d state=%s", mutations, lifecycle)
	}
	owner = "other"
	if _, e := s.oauthInstanceInvoke(ctx, id, in, instance); e == nil || mutations != 2 {
		t.Fatal("replay bypassed owner")
	}
}

func TestOAuthInstanceBindingProjectionRequiresProviderStatus(t *testing.T) {
	instance := oauthInstanceFixture()
	bindings := providerBindings([]any{instance}, "re8ch", "")
	if len(bindings) != 1 || bindings[0]["bindingRef"] != "binding://re8ch/provider/instance-uid" || bindings[0]["clientRef"] != instanceOAuthID || bindings[0]["bindingType"] != "oauth:client-reference" {
		t.Fatalf("unexpected provider binding %#v", bindings)
	}
	if got := providerBindings([]any{instance}, "other", ""); len(got) != 0 {
		t.Fatal("cross-organization binding published")
	}
	object(instance["status"])["phase"] = "Pending"
	if got := providerBindings([]any{instance}, "re8ch", ""); len(got) != 0 {
		t.Fatal("pending instance published invocation binding")
	}
	object(instance["status"])["phase"] = "Ready"
	delete(object(instance["status"]), "access")
	if got := providerBindings([]any{instance}, "re8ch", ""); len(got) != 0 {
		t.Fatal("unprovisioned instance published invocation binding")
	}
}
