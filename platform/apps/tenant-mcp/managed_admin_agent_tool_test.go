package main

import (
	"context"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"
)

func TestManagedAuthorizeAdapterMapsOnlyExplicitActions(t *testing.T) {
	_, _, fixture, _, _ := custodyFixture(t)
	in := fixture.Target
	in.Key = "managed-authorization-test"
	in.LoginMethod = "one-time-link"
	in.Action = "authorize"
	owner := identity{Subject: "00000000-0000-4000-8000-000000000099", Tenant: "admin", PlatformAdmin: true, Token: "private-owner-transit"}
	old := managedAdminAuthorizeHTTP
	t.Cleanup(func() { managedAdminAuthorizeHTTP = old })
	calls := 0
	leak := false
	managedAdminAuthorizeHTTP = &http.Client{Transport: custodyRoundTrip(func(r *http.Request) (*http.Response, error) {
		calls++
		if r.URL.String() != "https://api.re8ch.com/auth/v2/agent-session/authorize" || r.Header.Get("Authorization") != "Bearer "+owner.Token {
			t.Error("wrong authorization transport")
		}
		var target agentCustodyTarget
		if json.NewDecoder(r.Body).Decode(&target) != nil || target.Tenant != "re8ch" || target.Action != "" {
			t.Error("wrong target mapping")
		}
		receipt := map[string]any{"state": "planned", "planHash": strings.Repeat("a", 64), "custodyRef": "credential://agent-session/" + in.UID, "expiresAt": time.Now().Add(time.Minute), "authorizationId": "00000000-0000-4000-8000-000000000002", "version": 2, "grantExpiresAt": time.Now().Add(time.Hour), "authorizationPlanHash": strings.Repeat("a", 64), "runtimeGeneration": "1"}
		if leak {
			receipt["sessionId"] = "private"
		}
		raw, _ := json.Marshal(receipt)
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(string(raw)))}, nil
	})}
	if _, err := managedAdminAuthorize(context.Background(), owner, in); err != nil {
		t.Fatal(err)
	}
	leak = true
	if _, err := managedAdminAuthorize(context.Background(), owner, in); err == nil {
		t.Fatal("accepted private session fields in public receipt")
	}
	for _, action := range []string{"", "renew", "revoke"} {
		if _, ok := managedAdminAuthorizeAction(action); ok {
			t.Fatal("changed old bootstrap semantics")
		}
	}
	owner.Subject = in.UserID
	if _, err := managedAdminAuthorize(context.Background(), owner, in); err == nil || calls != 2 {
		t.Fatal("Agent self-authorized")
	}
}
