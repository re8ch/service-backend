package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func managedCustodyFixture(t *testing.T) (*server, *managedCustodyInput, *managedCustodyMeta, *int) {
	s, _, old, _, _ := custodyFixture(t)
	origK := agentCustodyKube
	oldPermit, oldSink := managedCustodyPermit, managedCustodySink
	oldVerify := managedCustodyVerifyIssued
	managedCustodyVerifyIssued = func(_ context.Context, t agentCustodyTarget, session agentCustodySession) (string, time.Time, error) {
		c, e := decodeClaims(session.Access)
		if e != nil || c.Subject != t.UserID {
			return "", time.Time{}, errors.New("invalid issued token")
		}
		return c.SessionID, time.Unix(c.Expires, 0), nil
	}
	t.Cleanup(func() {
		managedCustodyPermit = oldPermit
		managedCustodySink = oldSink
		managedCustodyVerifyIssued = oldVerify
	})
	target := old.Target
	target.Key = "managed-authorization-test"
	target.Action = "authorize"
	target.LoginMethod = "one-time-link"
	until := time.Now().UTC().Add(30 * time.Minute).Truncate(time.Second).Format(time.RFC3339)
	m := &managedCustodyMeta{managedCustodyFence: managedCustodyFence{AuthorizationID: "00000000-0000-4000-8000-000000000002", Version: 1, UserID: target.UserID, RuntimeUID: target.UID, ProviderSandboxID: target.SandboxID, CustodyRef: "credential://agent-session/" + target.UID}, State: "requested", LoginStarted: new(bool), ExpectedEmail: target.Email, OrganizationRef: "re8ch", LoginMethod: "one-time-link", AgentManaged: true, ExpiresAt: until, GrantExpiresAt: time.Now().Add(time.Hour).Format(time.RFC3339), Purpose: "managed-admin-agent", ActorUserID: "00000000-0000-4000-8000-000000000099"}
	managedCustodyPermit = func(context.Context, string, managedCustodyMeta) (managedCustodyMeta, error) { return *m, nil }
	var cm map[string]any
	rv := 0
	agentCustodyKube = func(ctx context.Context, method, path string, payload any) (map[string]any, error) {
		if strings.Contains(path, "tenantserviceinstances/") {
			return origK(ctx, method, path, payload)
		}
		if strings.Contains(path, "/configmaps/agent-session-") {
			return nil, kubeResponseError{Status: 404}
		}
		if method == http.MethodGet {
			if cm == nil {
				return nil, kubeResponseError{Status: 404}
			}
			raw, _ := json.Marshal(cm)
			var copy map[string]any
			_ = json.Unmarshal(raw, &copy)
			return copy, nil
		}
		if method == http.MethodPost && cm != nil {
			return nil, errors.New("conflict")
		}
		body := payload.(map[string]any)
		if method == http.MethodPut && asString(object(body["metadata"]), "resourceVersion") != fmt.Sprint(rv) {
			return nil, errors.New("CAS conflict")
		}
		rv++
		object(body["metadata"])["resourceVersion"] = fmt.Sprint(rv)
		cm = body
		return body, nil
	}
	calls := new(int)
	managedCustodySink = func(_ context.Context, action string, _ agentCustodyTarget, meta managedCustodyMeta, _ *agentCustodySession) (string, time.Time, error) {
		*calls++
		expiry, _ := time.Parse(time.RFC3339, meta.ExpiresAt)
		return meta.SessionID, expiry, nil
	}
	return s, &managedCustodyInput{Action: "authorize-plan", Target: target, Receipt: *m}, m, calls
}
func TestManagedCustodyPlanReserveSealAndLostResponse(t *testing.T) {
	s, in, m, calls := managedCustodyFixture(t)
	ctx := context.Background()
	proof, err := s.managedAgentCustody(ctx, m.ActorUserID, *in)
	if err != nil || proof.State != "planned" || proof.PreviousRevision != "absent" {
		t.Fatal(proof, err)
	}
	m.PlanHash = proof.PlanHash
	m.PreviousRevision = proof.PreviousRevision
	m.PreviousPlanHash = proof.PreviousPlanHash
	m.PreviousExpiresAt = proof.PreviousExpiresAt
	m.RuntimeGeneration = proof.RuntimeGeneration
	m.Version++
	m.State = "reserved"
	in.Action = "authorize-reserve"
	in.Receipt = *m
	proof, err = s.managedAgentCustody(ctx, m.ActorUserID, *in)
	if err != nil || proof.State != "reserved" || proof.Revision == "" {
		t.Fatal(proof, err)
	}
	m.Revision = proof.Revision
	m.Version++
	m.State = "login_started"
	in.Receipt = *m
	in.Action = "authorize-seal"
	sid := "00000000-0000-4000-8000-000000000003"
	in.Session = &agentCustodySession{Access: managedFixtureToken(in.Target.UserID, sid), Refresh: "private-never-ledger", ExpiresIn: 1800}
	original := managedCustodySink
	managedCustodySink = func(ctx context.Context, action string, target agentCustodyTarget, meta managedCustodyMeta, session *agentCustodySession) (string, time.Time, error) {
		if action == "seal" {
			*calls++
			return "", time.Time{}, errors.New("lost reply")
		}
		return original(ctx, action, target, meta, session)
	}
	if _, err = s.managedAgentCustody(ctx, m.ActorUserID, *in); err == nil {
		t.Fatal("lost seal accepted")
	}
	if _, err = s.managedAgentCustody(ctx, m.ActorUserID, *in); err == nil || *calls != 1 {
		t.Fatal("unknown seal repeated")
	}
	in.Action = "authorize-status"
	m.Version++
	in.Receipt = *m
	in.Session = nil
	proof, err = s.managedAgentCustody(ctx, m.ActorUserID, *in)
	if err != nil || proof.State != "sealed" || proof.SessionID != sid || proof.PreviousRevision != m.Revision {
		t.Fatal(proof, err)
	}
	raw, _ := json.Marshal(proof)
	if strings.Contains(string(raw), "private-never-ledger") {
		t.Fatal("token in metadata")
	}
}
func TestManagedCustodyRejectsPermitAndRuntimeDrift(t *testing.T) {
	s, in, m, calls := managedCustodyFixture(t)
	in.Receipt.Version++
	if _, err := s.managedAgentCustody(context.Background(), m.ActorUserID, *in); err == nil {
		t.Fatal("accepted stale permit")
	}
	in.Receipt = *m
	in.Target.SandboxID = "other"
	if _, err := s.managedAgentCustody(context.Background(), m.ActorUserID, *in); err == nil {
		t.Fatal("accepted runtime drift")
	}
	if *calls != 0 {
		t.Fatal("touched private sink")
	}
}

func TestManagedCustodyUnknownLoginCannotBeClaimedClosed(t *testing.T) {
	s, in, m, calls := managedCustodyFixture(t)
	yes := true
	m.LoginStarted = &yes
	m.State = "revoking"
	in.Action = "authorize-revoke"
	in.Target.Key = ""
	in.Receipt = *m
	if _, err := s.managedAgentCustody(context.Background(), "", *in); err == nil {
		t.Fatal("unknown issued session declared cleaned")
	}
	if *calls != 0 {
		t.Fatal("touched unknown session")
	}
}

func TestManagedCustodyServiceRequiresBothCredentialsAndNarrowAction(t *testing.T) {
	oldSecret, oldAuth := managedCustodyServiceSecret, agentCustodyAuthenticate
	oldPermit := managedCustodyPermit
	managedCustodyPermit = func(context.Context, string, managedCustodyMeta) (managedCustodyMeta, error) {
		return managedCustodyMeta{}, errors.New("no matching grant")
	}
	t.Cleanup(func() {
		managedCustodyServiceSecret = oldSecret
		agentCustodyAuthenticate = oldAuth
		managedCustodyPermit = oldPermit
	})
	managedCustodyServiceSecret = func(context.Context) (string, error) { return "private-custody-secret", nil }
	agentCustodyAuthenticate = func(context.Context, *server, string) (identity, error) {
		return identity{}, errors.New("not a human owner")
	}
	t.Setenv("MANAGED_ADMIN_AGENT_SERVICE_ROLE_KEY", "private-gotrue-service-key")
	for _, tc := range []struct {
		secret, bearer, action string
		code                   int
	}{{"", "private-gotrue-service-key", "authorize-refresh", 401}, {"private-custody-secret", "wrong", "authorize-refresh", 403}, {"private-custody-secret", "private-gotrue-service-key", "authorize-plan", 403}, {"private-custody-secret", "private-gotrue-service-key", "authorize-seal", 403}, {"private-custody-secret", "private-gotrue-service-key", "authorize-refresh", 409}} {
		body, _ := json.Marshal(managedCustodyInput{Action: tc.action})
		r := httptest.NewRequest("POST", "/internal/managed-agent-session-custody", strings.NewReader(string(body)))
		r.Header.Set("X-Forwarded-Proto", "https")
		r.Header.Set("X-RE8CH-Custody-Service-Token", tc.secret)
		r.Header.Set("Authorization", "Bearer "+tc.bearer)
		w := httptest.NewRecorder()
		(&server{}).managedAgentCustodyHTTP(w, r)
		if w.Code != tc.code {
			t.Fatalf("action %s got %d want %d", tc.action, w.Code, tc.code)
		}
	}
}
