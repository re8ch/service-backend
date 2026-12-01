package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strings"
	"testing"
	"time"
)

func custodyFixture(t *testing.T) (*server, identity, agentCustodyInput, *map[string]any, *int) {
	t.Helper()
	oldK, oldSink, oldVerify := agentCustodyKube, agentCustodySink, agentCustodyVerifySession
	t.Cleanup(func() { agentCustodyKube = oldK; agentCustodySink = oldSink; agentCustodyVerifySession = oldVerify })
	target := agentCustodyTarget{UserID: "a5881e3d-c8ca-4662-9d0f-bd41b3e79dcd", UID: "43aafdd3-a1aa-4e90-9f65-9b0ae08eb436", Tenant: "re8ch", Email: "aurora@re8ch.com", SandboxID: "1ec5b2aff241444abfa0540eff315be1", Managed: true, Key: "custody-test"}
	boundary := agentCustodyBoundary{Name: "centurion-aurora", Mailbox: "centurion-aurora-mail", Target: target}
	raw, _ := json.Marshal([]agentCustodyBoundary{boundary})
	t.Setenv("AGENT_SESSION_CUSTODY_TARGETS", string(raw))
	var stored map[string]any
	calls := 0
	agentCustodyKube = func(ctx context.Context, method, path string, payload any) (map[string]any, error) {
		if strings.Contains(path, "tenantserviceinstances/") {
			name := path[strings.LastIndex(path, "/")+1:]
			spec := map[string]any{"tenantRef": target.Tenant, "lifecycle": "Requested", "serviceClass": "sandbox.runtime.v1"}
			status := map[string]any{"phase": "Ready", "access": map[string]any{"providerSandboxId": target.SandboxID}}
			if name == boundary.Mailbox {
				spec["serviceClass"] = "collaboration.stalwart.v1"
				spec["parameters"] = map[string]any{"identityUserRef": target.UserID}
				status["access"] = map[string]any{"email": target.Email}
			}
			return map[string]any{"metadata": map[string]any{"uid": target.UID, "labels": map[string]any{"tenancy.re8ch.com/tenant": target.Tenant}}, "spec": spec, "status": status}, nil
		}
		switch method {
		case http.MethodGet:
			if stored == nil {
				return nil, kubeResponseError{Status: 404}
			}
			raw, _ := json.Marshal(stored)
			var copy map[string]any
			_ = json.Unmarshal(raw, &copy)
			return copy, nil
		case http.MethodPost:
			if stored != nil {
				return nil, errors.New("conflict")
			}
			stored = payload.(map[string]any)
			return stored, nil
		case http.MethodPut:
			stored = payload.(map[string]any)
			return stored, nil
		}
		return nil, errors.New("unexpected")
	}
	agentCustodySink = func(context.Context, string, agentCustodyTarget, agentCustodyReceipt, *agentCustodySession) error {
		calls++
		return nil
	}
	agentCustodyVerifySession = func(context.Context, *server, string) (identity, error) { return identity{Subject: target.UserID}, nil }
	return &server{}, identity{Subject: "human-admin", Tenant: "admin", PlatformAdmin: true}, agentCustodyInput{Action: "reserve", Target: target, Receipt: agentCustodyReceipt{State: "reserved", PlanHash: strings.Repeat("a", 64), Ref: "credential://agent-session/" + target.UID, Expires: time.Now().UTC().Add(30 * time.Minute)}}, &stored, &calls
}
func TestAgentCustodyCASAndOpaqueReceipt(t *testing.T) {
	s, id, in, stored, calls := custodyFixture(t)
	ctx := context.Background()
	r, err := s.agentSessionCustody(ctx, id, in)
	if err != nil || r.State != "reserved" {
		t.Fatal(r, err)
	}
	in.Action = "seal"
	in.Session = &agentCustodySession{Access: "secret-access", Refresh: "secret-refresh", ExpiresIn: 3600}
	r, err = s.agentSessionCustody(ctx, id, in)
	if err != nil || r.State != "sealed" || *calls != 1 {
		t.Fatal(r, err, *calls)
	}
	encoded, _ := json.Marshal([]any{r, *stored})
	if strings.Contains(string(encoded), "secret-") {
		t.Fatal("session leaked into receipt or CAS record")
	}
	_, err = s.agentSessionCustody(ctx, id, in)
	if err != nil || *calls != 1 {
		t.Fatal("replay repeated sink", err)
	}
	in.Target.Key = "another"
	if _, err = s.agentSessionCustody(ctx, id, in); err == nil {
		t.Fatal("accepted different reservation")
	}
}
func TestAgentCustodyRejectsCrossIdentityAndUnknownRuntime(t *testing.T) {
	s, id, in, _, calls := custodyFixture(t)
	ctx := context.Background()
	for _, mutate := range []func(*agentCustodyTarget){func(v *agentCustodyTarget) { v.UserID = "789281c2-4061-4e77-b9fd-39d7cec19a86" }, func(v *agentCustodyTarget) { v.Tenant = "admin" }, func(v *agentCustodyTarget) { v.SandboxID = "other" }, func(v *agentCustodyTarget) { v.Managed = false }} {
		bad := in
		mutate(&bad.Target)
		if _, err := s.agentSessionCustody(ctx, id, bad); err == nil {
			t.Fatal("accepted mismatched exact target")
		}
	}
	if *calls != 0 {
		t.Fatal("boundary touched sink")
	}
}
func TestAgentCustodyWrongSessionAndFailureRequireRecovery(t *testing.T) {
	s, id, in, stored, calls := custodyFixture(t)
	ctx := context.Background()
	if _, err := s.agentSessionCustody(ctx, id, in); err != nil {
		t.Fatal(err)
	}
	in.Action = "seal"
	in.Session = &agentCustodySession{Access: "secret-access", Refresh: "secret-refresh", ExpiresIn: 3600}
	agentCustodyVerifySession = func(context.Context, *server, string) (identity, error) { return identity{Subject: "another"}, nil }
	if _, err := s.agentSessionCustody(ctx, id, in); err == nil || *calls != 0 {
		t.Fatal("wrong session reached sink")
	}
	agentCustodyVerifySession = func(context.Context, *server, string) (identity, error) {
		return identity{Subject: in.Target.UserID}, nil
	}
	agentCustodySink = func(context.Context, string, agentCustodyTarget, agentCustodyReceipt, *agentCustodySession) error {
		return errors.New("private failure secret-access")
	}
	if _, err := s.agentSessionCustody(ctx, id, in); err == nil || strings.Contains(err.Error(), "secret-access") {
		t.Fatal("sink failure leaked")
	}
	if !strings.Contains((*stored)["data"].(map[string]string)["record"], "recovery_required") {
		t.Fatal("failure not terminal")
	}
	if _, err := s.agentSessionCustody(ctx, id, in); err == nil {
		t.Fatal("retry resealed failed reservation")
	}
}
