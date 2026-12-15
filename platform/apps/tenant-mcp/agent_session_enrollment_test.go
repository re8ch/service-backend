package main

import (
	"context"
	"net/http"
	"strings"
	"testing"
	"time"
)

func TestDynamicOrdinaryEnrollment(t *testing.T) {
	s, admin, in, stored, calls := custodyFixture(t)
	ctx := context.Background()
	in.Target.UserID = "11111111-2222-4333-8444-555555555555"
	agentCustodyVerifySession = func(context.Context, *server, string) (identity, error) {
		return identity{Subject: in.Target.UserID}, nil
	}
	in.Target.LoginMethod = "one-time-link"
	t.Setenv("AGENT_SESSION_CUSTODY_TARGETS", "[]")
	base := agentCustodyKube
	get := func(name string) map[string]any {
		v, _ := base(ctx, http.MethodGet, custodyInstances+"/"+name, nil)
		object(v["metadata"])["name"] = name
		if name == "centurion-aurora-mail" {
			object(object(v["spec"])["parameters"])["identityUserRef"] = in.Target.UserID
		}
		return v
	}
	runtime, mail := get("runtime"), get("centurion-aurora-mail")
	items := []any{runtime, mail}
	agentCustodyKube = func(ctx context.Context, method, path string, payload any) (map[string]any, error) {
		if path == custodyInstances {
			return map[string]any{"items": items}, nil
		}
		if strings.HasPrefix(path, custodyInstances+"/") {
			return get(strings.TrimPrefix(path, custodyInstances+"/")), nil
		}
		return base(ctx, method, path, payload)
	}
	if _, err := agentCustodyValidateTarget(ctx, in.Target); err == nil {
		t.Fatal("ordinary enrollment granted privileged scope")
	}
	for _, key := range []string{"password", "tenant", "mail", "sandbox", "ambiguous", "missing"} {
		bad := in.Target
		switch key {
		case "password":
			bad.LoginMethod = "password"
		case "tenant":
			bad.Tenant = "other"
		case "mail":
			bad.Email = "someone@example.org"
		case "sandbox":
			bad.SandboxID = "different"
		case "ambiguous":
			items = []any{runtime, mail, mail}
		case "missing":
			items = []any{runtime}
		}
		if _, err := ordinaryCustodyTarget(ctx, bad, true); err == nil {
			t.Fatal("accepted", key)
		}
		items = []any{runtime, mail}
	}
	priorCheck := custodyCubeCheck
	t.Cleanup(func() { custodyCubeCheck = priorCheck })
	custodyCubeCheck = func(context.Context, agentCustodyTarget, bool) error { return context.Canceled }
	if _, err := s.agentSessionCustody(ctx, admin, in); err == nil || *stored != nil {
		t.Fatal("unverified Cube owner")
	}
	custodyCubeCheck = func(context.Context, agentCustodyTarget, bool) error { return nil }
	if _, err := s.agentSessionCustody(ctx, identity{Subject: "member", Tenant: "re8ch"}, in); err == nil {
		t.Fatal("non-admin paired a runtime")
	}
	preview := in
	preview.Action = "plan"
	if r, err := s.agentSessionCustody(ctx, admin, preview); err != nil || r.State != "planned" || *stored != nil {
		t.Fatal("preview", err)
	}
	if _, err := s.agentSessionCustody(ctx, admin, in); err != nil {
		t.Fatal(err)
	}
	in.Action = "seal"
	in.Session = &agentCustodySession{Access: "sample", Refresh: "sample", ExpiresIn: 3600}
	for i := 0; i < 2; i++ {
		if _, err := s.agentSessionCustody(ctx, admin, in); err != nil {
			t.Fatal(err)
		}
	}
	if *calls != 1 {
		t.Fatal("duplicate write")
	}
	object((*stored)["metadata"])["resourceVersion"] = "1"
	renew := agentCustodyInput{Action: "renew-plan", Target: in.Target, Receipt: in.Receipt}
	renew.Target.Action = "renew"
	renew.Target.Key = "renew-key"
	if _, err := s.agentSessionCustody(ctx, admin, renew); err != nil {
		t.Fatal("renew preview", err)
	}
	targets := expiryTargets(nil, items)
	if len(targets) != 1 || targets[0].Target.UID != in.Target.UID || len(expiryTargets(targets, items)) != 1 {
		t.Fatal("expiry discovery")
	}
	if err := s.expireAgentCustody(ctx, in.Target.UID, time.Now().Add(time.Hour)); err != nil || *calls != 2 {
		t.Fatal("cleanup", err)
	}
}
