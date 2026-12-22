package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"testing"
	"time"
)

func managedFixtureToken(subject, session string) string {
	b, _ := json.Marshal(map[string]any{"iss": supabaseIssuer, "aud": "authenticated", "sub": subject, "session_id": session, "exp": time.Now().Add(time.Hour).Unix()})
	return "eyJhbGciOiJub25lIn0." + base64.RawURLEncoding.EncodeToString(b) + ".signature"
}
func TestManagedAdmissionFreshAndExact(t *testing.T) {
	subject := "a5881e3d-c8ca-4662-9d0f-bd41b3e79dcd"
	session := "00000000-0000-4000-8000-000000000001"
	token := managedFixtureToken(subject, session)
	yes := true
	permit := managedAdminAgentAuthorization{Authorized: &yes, UserID: subject, SessionID: session, AuthorizationID: "00000000-0000-4000-8000-000000000002", Version: 3, RuntimeUID: "43aafdd3-a1aa-4e90-9f65-9b0ae08eb436", SandboxID: "exact-sandbox", SourceOrganization: "re8ch", PrivilegedOrganization: "admin", Role: "admin", Expires: time.Now().Add(time.Minute), GrantExpires: time.Now().Add(time.Hour), StandingGrantUntil: time.Now().Add(2 * time.Hour)}
	calls := 0
	endpoint := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.Method != "GET" || r.URL.RawQuery != "" || r.Header.Get("Authorization") != "Bearer "+token || r.Header.Get("Accept-Profile") != "api" {
			t.Error("attestation request changed")
		}
		writeJSON(w, 200, permit)
	}))
	defer endpoint.Close()
	t.Setenv("MANAGED_ADMIN_AGENT_AUTHORIZATION_URL", endpoint.URL)
	id := identity{Subject: subject, Tenant: "admin", OrganizationRef: "admin", RuntimeTenantRef: "admin"}
	for _, org := range []string{"admin", "re8ch"} {
		id.Tenant = org
		id.OrganizationRef = org
		id.RuntimeTenantRef = org
		if err := managedAdminAgentAdmission(context.Background(), token, id); err != nil {
			t.Fatal(err)
		}
	}
	yes = false
	if err := managedAdminAgentAdmission(context.Background(), token, id); err == nil {
		t.Fatal("revoked grant reused")
	}
	if calls != 3 {
		t.Fatal("attestation cached")
	}
	yes = true
	for name, mutate := range map[string]func(){"session": func() { permit.SessionID = "00000000-0000-4000-8000-000000000003" }, "expired": func() { permit.Expires = time.Now().Add(-time.Second) }, "owner tenant": func() { permit.SourceOrganization = "other" }, "lease ceiling": func() { permit.Expires = permit.GrantExpires.Add(time.Second) }} {
		t.Run(name, func(t *testing.T) {
			old := permit
			defer func() { permit = old }()
			mutate()
			if managedAdminAgentAdmission(context.Background(), token, id) == nil {
				t.Fatal("accepted invalid grant")
			}
		})
	}
	id.Tenant = "other"
	id.OrganizationRef = "other"
	id.RuntimeTenantRef = "other"
	if managedAdminAgentAdmission(context.Background(), token, id) == nil {
		t.Fatal("accepted arbitrary tenant")
	}
}
func TestManagedAdmissionLeavesHumanUnchanged(t *testing.T) {
	if err := managedAdminAgentAdmission(context.Background(), "unused", identity{Subject: "human"}); err != nil {
		t.Fatal(err)
	}
}

func TestManagedAdmissionRunsOutsideAuthenticationFlight(t *testing.T) {
	subject := "53c76433-43ad-48da-9638-2d2ccc40d41e"
	session := "00000000-0000-4000-8000-000000000001"
	token := managedFixtureToken(subject, session)
	goTrue := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { writeJSON(w, 200, map[string]string{"id": subject}) }))
	defer goTrue.Close()
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, map[string]string{"tenantRef": "re8ch", "organizationRef": "re8ch", "runtimeTenantRef": "re8ch", "role": "admin", "defaultNamespace": "re8ch-default"})
	}))
	defer control.Close()
	attests := 0
	attest := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		attests++
		writeJSON(w, 200, map[string]bool{"authorized": false})
	}))
	defer attest.Close()
	t.Setenv("SUPABASE_USER_URL", goTrue.URL)
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test-only")
	t.Setenv("MANAGED_ADMIN_AGENT_AUTHORIZATION_URL", attest.URL)
	s := &server{}
	for range 2 {
		if _, err := s.authenticate(context.Background(), token, "re8ch"); err == nil {
			t.Fatal("accepted revoked canonical session")
		}
	}
	if attests != 2 {
		t.Fatalf("wanted fresh grant check each call, got %d", attests)
	}
}

func TestManagedBearerNeverEntersAutoEntitlementSessionGateway(t *testing.T) {
	subject := "a5881e3d-c8ca-4662-9d0f-bd41b3e79dcd"
	token := managedFixtureToken(subject, "00000000-0000-4000-8000-000000000001")
	auto := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		t.Error("canonical pending session entered auto-entitlement gateway")
		w.WriteHeader(500)
	}))
	defer auto.Close()
	t.Setenv("PLATFORM_SESSION_URL", auto.URL)
	user := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { writeJSON(w, 200, map[string]string{"id": subject}) }))
	defer user.Close()
	t.Setenv("SUPABASE_USER_URL", user.URL)
	attest := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { writeJSON(w, 200, map[string]bool{"authorized": false}) }))
	defer attest.Close()
	t.Setenv("MANAGED_ADMIN_AGENT_AUTHORIZATION_URL", attest.URL)
	t.Setenv("TENANT_CONTROL_URL", auto.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test")
	if _, err := (&server{}).authenticate(context.Background(), token, "admin"); err == nil {
		t.Fatal("pending managed session admitted")
	}
}

func TestCenturionMembershipIsLiveAndNeverAdmin(t *testing.T) {
	const subject = "789281c2-4061-4e77-b9fd-39d7cec19a86"
	if len(retiredCenturion) != 10 {
		t.Fatal("unexpected cohort")
	}
	for sub := range retiredCenturion {
		if !managedAdminAgentSubjects[sub] {
			t.Fatal("legacy custody exclusion lost")
		}
	}
	token := managedFixtureToken(subject, "00000000-0000-4000-8000-000000000001")
	user := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer "+token {
			t.Error("wrong bearer")
		}
		writeJSON(w, 200, map[string]string{"id": subject})
	}))
	defer user.Close()
	t.Setenv("SUPABASE_USER_URL", user.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test")
	s := &server{}
	for _, tc := range []struct {
		selected, role string
		status         int
		allowed        bool
	}{
		{"re8ch", "viewer", 200, true}, {"re8ch", "viewer", 403, false}, {"re8ch", "admin", 200, false},
		{"re8ch", "operator", 200, true}, {"admin", "viewer", 200, false}, {"", "viewer", 200, true},
	} {
		control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			writeJSON(w, tc.status, map[string]string{"tenantRef": "re8ch", "runtimeTenantRef": "re8ch", "role": tc.role, "defaultNamespace": "re8ch-default"})
		}))
		t.Setenv("TENANT_CONTROL_URL", control.URL)
		id, err := s.authenticate(context.Background(), token, tc.selected)
		control.Close()
		if (err == nil) != tc.allowed || (tc.allowed && id.Role != "viewer") || id.PlatformAdmin || err == errTenantUnassigned {
			t.Fatalf("case %+v: %v", tc, err)
		}
	}
}

func TestCenturionUsesActiveOrganizationAfterSelection(t *testing.T) {
	const sub = "789281c2-4061-4e77-b9fd-39d7cec19a86"
	token := managedFixtureToken(sub, "00000000-0000-4000-8000-000000000001")
	user := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, map[string]string{"id": sub})
	}))
	defer user.Close()
	t.Setenv("SUPABASE_USER_URL", user.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test")
	s := &server{}
	for _, tc := range []struct {
		tenant, runtime, role string
		ok                    bool
	}{
		{"personal-" + sub, "personal-standard", "admin", true},
		{"re8ch", "re8ch", "operator", true},
		{"personal-other", "personal-standard", "admin", false},
		{"admin", "admin", "admin", false},
	} {
		control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			writeJSON(w, 200, map[string]string{"tenantRef": tc.tenant, "runtimeTenantRef": tc.runtime, "role": tc.role, "defaultNamespace": "default"})
		}))
		t.Setenv("TENANT_CONTROL_URL", control.URL)
		id, err := s.authenticate(context.Background(), token, "")
		control.Close()
		if (err == nil) != tc.ok || id.PlatformAdmin || (tc.ok && id.Tenant != tc.tenant) {
			t.Fatalf("%+v: %v", tc, err)
		}
	}
}
