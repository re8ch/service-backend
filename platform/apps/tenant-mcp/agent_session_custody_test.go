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
	oldK, oldSink, oldVerify, oldLogout := agentCustodyKube, agentCustodySink, agentCustodyVerifySession, agentCustodyLogoutIssued
	t.Cleanup(func() {
		agentCustodyKube = oldK
		agentCustodySink = oldSink
		agentCustodyVerifySession = oldVerify
		agentCustodyLogoutIssued = oldLogout
	})
	agentCustodyLogoutIssued = func(context.Context, agentCustodyTarget, agentCustodySession) error { return nil }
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
			status := map[string]any{"phase": "Ready", "observedGeneration": float64(1), "access": map[string]any{"providerSandboxId": target.SandboxID}}
			if name == boundary.Mailbox {
				spec["serviceClass"] = "collaboration.stalwart.v1"
				spec["parameters"] = map[string]any{"identityUserRef": target.UserID}
				status["access"] = map[string]any{"email": target.Email}
			}
			return map[string]any{"metadata": map[string]any{"uid": target.UID, "generation": float64(1), "labels": map[string]any{"tenancy.re8ch.com/tenant": target.Tenant}}, "spec": spec, "status": status}, nil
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

func TestCustodySealingExpiryInterleaveCompensatesAndRechecksLateWrites(t *testing.T) {
	s, id, in, stored, _ := custodyFixture(t)
	ctx := context.Background()
	if _, err := s.agentSessionCustody(ctx, id, in); err != nil {
		t.Fatal(err)
	}
	native := agentCustodyKube
	agentCustodyKube = func(ctx context.Context, method, path string, payload any) (map[string]any, error) {
		if method == http.MethodPut {
			candidate := payload.(map[string]any)["data"].(map[string]string)["record"]
			present := (*stored)["data"].(map[string]string)["record"]
			if strings.Contains(candidate, `"state":"sealed"`) && strings.Contains(present, `"state":"revoked"`) {
				return nil, kubeResponseError{Status: 409}
			}
		}
		return native(ctx, method, path, payload)
	}
	started, release := make(chan struct{}), make(chan struct{})
	filePresent, refreshActive := false, false
	revokeCalls := 0
	agentCustodySink = func(_ context.Context, action string, _ agentCustodyTarget, _ agentCustodyReceipt, _ *agentCustodySession) error {
		if action == "seal" {
			close(started)
			<-release
			filePresent, refreshActive = true, true
			return nil
		}
		revokeCalls++
		filePresent, refreshActive = false, false
		return nil
	}
	in.Action = "seal"
	in.Session = &agentCustodySession{Access: "test-private-access", Refresh: "test-private-refresh", ExpiresIn: 3600}
	result := make(chan error, 1)
	go func() { _, err := s.agentSessionCustody(ctx, id, in); result <- err }()
	<-started
	// Expiry sees no file yet, records revoked, then the old sink write finishes.
	if err := s.expireAgentCustody(ctx, in.Target.UID, in.Receipt.Expires.Add(time.Second)); err != nil {
		t.Fatal(err)
	}
	close(release)
	if err := <-result; err == nil {
		t.Fatal("stale sealing CAS unexpectedly succeeded")
	}
	if filePresent || refreshActive || revokeCalls != 2 {
		t.Fatal("sink-local CAS compensation missing", revokeCalls)
	}
	// Even a later buffered write must not hide behind the revoked state.
	filePresent, refreshActive = true, true
	if err := s.expireAgentCustody(ctx, in.Target.UID, in.Receipt.Expires.Add(time.Second)); err != nil {
		t.Fatal(err)
	}
	if filePresent || refreshActive || revokeCalls != 3 {
		t.Fatal("revoked receipt skipped residual cleanup", revokeCalls)
	}
}

func TestCustodyInvalidatedSandboxRejectsUseButAllowsRevocation(t *testing.T) {
	_, _, in, _, _ := custodyFixture(t)
	original := agentCustodyKube
	agentCustodyKube = func(ctx context.Context, method, path string, payload any) (map[string]any, error) {
		v, err := original(ctx, method, path, payload)
		if err == nil && strings.HasSuffix(path, "/centurion-aurora") {
			status := object(v["status"])
			object(status["access"])["consumable"] = false
			object(status["access"])["providerState"] = "unknown"
		}
		return v, err
	}
	if _, err := agentCustodyValidateTargetMode(context.Background(), in.Target, true); err == nil {
		t.Fatal("invalidated Ready sandbox allowed custody use")
	}
	if _, err := agentCustodyValidateTargetMode(context.Background(), in.Target, false); err != nil {
		t.Fatal("retained cleanup identity did not permit revocation", err)
	}
}

func TestCustodyCleanupLifecycleAndOwnership(t *testing.T) {
	for _, tc := range []struct {
		lifecycle, phase string
		allowed          bool
	}{
		{"Requested", "Ready", true}, {"Requested", "Failed", true},
		{"Suspended", "Suspended", true}, {"Deleting", "Deleted", true},
		{"Unknown", "Failed", false}, {"Deleted", "Deleted", false}, {"", "Ready", false},
	} {
		t.Run(tc.lifecycle+"-"+tc.phase, func(t *testing.T) {
			s, actor, in, _, calls := custodyFixture(t)
			if _, err := s.agentSessionCustody(context.Background(), actor, in); err != nil {
				t.Fatal(err)
			}
			original := agentCustodyKube
			agentCustodyKube = func(ctx context.Context, method, path string, payload any) (map[string]any, error) {
				v, err := original(ctx, method, path, payload)
				if err == nil && strings.Contains(path, "tenantserviceinstances/") {
					object(v["spec"])["lifecycle"] = tc.lifecycle
					if strings.HasSuffix(path, "/centurion-aurora") {
						status := object(v["status"])
						status["phase"] = tc.phase
						object(status["access"])["consumable"] = false
					}
				}
				return v, err
			}
			// Neither sealing nor renewal may use this invalidated observation.
			if _, err := agentCustodyValidateTarget(context.Background(), in.Target); err == nil {
				t.Fatal("invalidated runtime accepted for use")
			}
			in.Action = "revoke"
			for _, field := range []string{"tenant", "uid", "user", "actor"} {
				bad, badActor := in, actor
				switch field {
				case "tenant":
					bad.Target.Tenant = "admin"
				case "uid":
					bad.Target.UID = "22222222-2222-4222-8222-222222222222"
				case "user":
					bad.Target.UserID = "22222222-2222-4222-8222-222222222222"
				case "actor":
					badActor.Subject = "other-actor"
				}
				if _, err := s.agentSessionCustody(context.Background(), badActor, bad); err == nil {
					t.Fatal("cleanup accepted mismatched " + field)
				}
			}
			if *calls != 0 {
				t.Fatal("rejected cleanup reached provider")
			}
			r, err := s.agentSessionCustody(context.Background(), actor, in)
			if tc.allowed {
				if err != nil || r.State != "revoked" || *calls != 1 {
					t.Fatal("cleanup not executed", r, err, *calls)
				}
			} else if err == nil || *calls != 0 {
				t.Fatal("unknown lifecycle reached cleanup", err, *calls)
			}
		})
	}
}
