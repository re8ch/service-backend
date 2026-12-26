package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestOAuthLifecycleNativePlanApplyReplayAndOwnership(t *testing.T) {
	const appID = "4b21d13d-c8b3-47a9-a71a-7eeb12998db9"
	state, owner, mutationCount := "active", "re8ch", 0
	reject, wrongReadback := false, false
	upstream := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost || r.Header.Get("Authorization") != "Bearer human-token" {
			t.Fatal("native authority lost the human bearer")
		}
		switch r.URL.Path {
		case "/rpc/my_oauth_applications":
			writeJSON(w, 200, []map[string]any{{"application_id": appID, "owner_org_ref": owner, "lifecycle": state, "client_secret": "must-not-leak"}})
		case "/rpc/set_oauth_application_lifecycle":
			mutationCount++
			var body map[string]any
			if json.NewDecoder(r.Body).Decode(&body) != nil || len(body) != 2 || body["p_application_id"] != appID {
				t.Fatal("unexpected native lifecycle arguments")
			}
			if reject {
				writeJSON(w, 403, map[string]any{"clientSecret": "must-not-leak"})
				return
			}
			desired := body["p_lifecycle"].(string)
			if !wrongReadback {
				state = desired
			}
			writeJSON(w, 200, map[string]any{"applicationId": appID, "ownerOrgRef": owner, "lifecycle": desired, "clientSecret": "must-not-leak"})
		default:
			t.Fatalf("unexpected native operation %s", r.URL.Path)
		}
	}))
	defer upstream.Close()
	old := openOAuthHTTPClient
	openOAuthHTTPClient = upstream.Client()
	t.Cleanup(func() { openOAuthHTTPClient = old })
	t.Setenv("OPEN_OAUTH_URL", upstream.URL)
	id := identity{Subject: "actor", Tenant: "re8ch", OrganizationRef: "re8ch", Role: "admin", Token: "human-token"}
	ctx := context.WithValue(context.Background(), identityKey{}, id)
	in := oauthLifecycleInput{ApplicationID: appID, Lifecycle: "suspended", IdempotencyKey: "incident-3767-suspend"}
	plan, err := setOAuthApplicationLifecycle(ctx, in)
	if err != nil || mutationCount != 0 {
		t.Fatalf("preview mutated or failed: %v", err)
	}
	in.Apply = true
	in.PlanHash = plan["planHash"].(string)
	for _, field := range []string{"hash", "key", "actor", "org", "service"} {
		bad, caller := in, id
		switch field {
		case "hash":
			bad.PlanHash = "wrong"
		case "key":
			bad.IdempotencyKey = "different-key"
		case "actor":
			caller.Subject = "other"
		case "org":
			caller.OrganizationRef = "other"
		case "service":
			caller.Service = true
		}
		if _, e := setOAuthApplicationLifecycle(context.WithValue(ctx, identityKey{}, caller), bad); e == nil {
			t.Fatalf("accepted changed %s", field)
		}
	}
	if mutationCount != 0 {
		t.Fatal("invalid plans reached native mutation")
	}
	result, err := setOAuthApplicationLifecycle(ctx, in)
	if err != nil || state != "suspended" || mutationCount != 1 || result["applied"] != true {
		t.Fatalf("apply failed %v %v", result, err)
	}
	raw, _ := json.Marshal(result)
	if strings.Contains(string(raw), "must-not-leak") {
		t.Fatal("native secret escaped metadata allowlist")
	}
	if result, err = setOAuthApplicationLifecycle(ctx, in); err != nil || result["nativeStateReplay"] != true || mutationCount != 2 {
		t.Fatalf("exact native replay failed %v", err)
	}
	reject = true
	if _, err = setOAuthApplicationLifecycle(ctx, in); err == nil || mutationCount != 3 {
		t.Fatal("replay bypassed current native authorization")
	}
	reject = false
	state = "deleted"
	if _, err = setOAuthApplicationLifecycle(ctx, in); err == nil || mutationCount != 3 {
		t.Fatal("deleted application was restored or mutated")
	}
	state = "active"
	owner = "other"
	if _, err = setOAuthApplicationLifecycle(ctx, in); err == nil {
		t.Fatal("foreign owner application accepted")
	}
	owner = "re8ch"
	wrongReadback = true
	if _, err = setOAuthApplicationLifecycle(ctx, in); err == nil {
		t.Fatal("unconfirmed lifecycle readback accepted")
	}
}

func TestOAuthLifecycleRejectsUnsupportedInputBeforeNetwork(t *testing.T) {
	ctx := context.WithValue(context.Background(), identityKey{}, identity{Subject: "actor", Tenant: "re8ch", Token: "human-token"})
	for _, in := range []oauthLifecycleInput{{ApplicationID: "not-an-id", Lifecycle: "suspended", IdempotencyKey: "valid-key"}, {ApplicationID: "4b21d13d-c8b3-47a9-a71a-7eeb12998db9", Lifecycle: "deleted", IdempotencyKey: "valid-key"}, {ApplicationID: "4b21d13d-c8b3-47a9-a71a-7eeb12998db9", Lifecycle: "active", IdempotencyKey: " short "}} {
		if _, err := setOAuthApplicationLifecycle(ctx, in); err == nil {
			t.Fatal("invalid lifecycle input accepted")
		}
	}
}
