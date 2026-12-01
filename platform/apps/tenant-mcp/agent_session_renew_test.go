package main

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"strconv"
	"strings"
	"testing"
	"time"
)

func renewalFixture(t *testing.T) (*server, identity, agentCustodyInput, *map[string]any, *[]string) {
	s, id, in, stored, _ := custodyFixture(t)
	ctx := context.Background()
	if _, e := s.agentSessionCustody(ctx, id, in); e != nil {
		t.Fatal(e)
	}
	in.Action = "seal"
	in.Session = &agentCustodySession{Access: "old-private", Refresh: "old-refresh", ExpiresIn: 3600}
	if _, e := s.agentSessionCustody(ctx, id, in); e != nil {
		t.Fatal(e)
	}
	object((*stored)["metadata"])["resourceVersion"] = "1"
	native := agentCustodyKube
	n := 1
	agentCustodyKube = func(ctx context.Context, m, p string, v any) (map[string]any, error) {
		if m == http.MethodPut {
			candidate := v.(map[string]any)
			if asString(object(candidate["metadata"]), "resourceVersion") != asString(object((*stored)["metadata"]), "resourceVersion") {
				return nil, kubeResponseError{Status: 409}
			}
			n++
			object(candidate["metadata"])["resourceVersion"] = strconv.Itoa(n)
		}
		out, err := native(ctx, m, p, v)
		if err != nil {
			return out, err
		}
		raw, _ := json.Marshal(out)
		var copy map[string]any
		_ = json.Unmarshal(raw, &copy)
		return copy, nil
	}
	events := []string{}
	agentCustodySink = func(_ context.Context, a string, _ agentCustodyTarget, _ agentCustodyReceipt, _ *agentCustodySession) error {
		events = append(events, a)
		return nil
	}
	agentCustodyLogoutIssued = func(context.Context, agentCustodyTarget, agentCustodySession) error {
		events = append(events, "logout-new")
		return nil
	}
	var old agentCustodyRecord
	_ = json.Unmarshal([]byte((*stored)["data"].(map[string]string)["record"]), &old)
	in = agentCustodyInput{Action: "renew-plan", Target: in.Target, Receipt: old.Receipt}
	in.Target.Action = "renew"
	in.Target.Key = "renew-key"
	in.Target.LoginMethod = "one-time-link"
	return s, id, in, stored, &events
}
func TestRenewalCASReplayAndMetadataOnly(t *testing.T) {
	s, id, in, stored, events := renewalFixture(t)
	ctx := context.Background()
	plan, e := s.agentSessionCustody(ctx, id, in)
	if e != nil || plan.Revision != "1" || plan.PreviousRevision != "1" {
		t.Fatal(plan, e)
	}
	in.Action = "renew-reserve"
	in.Receipt = plan
	r, e := s.agentSessionCustody(ctx, id, in)
	if e != nil || r.State != "reserved" || r.Revision == "1" {
		t.Fatal(r, e)
	}
	in.Action = "reseal"
	in.Receipt = r
	in.Session = &agentCustodySession{Access: "new-private", Refresh: "new-refresh", ExpiresIn: 3600}
	r, e = s.agentSessionCustody(ctx, id, in)
	if e != nil || r.State != "sealed" {
		t.Fatal(r, e)
	}
	if strings.Join(*events, ",") != "reseal,renew-complete" {
		t.Fatal(*events)
	}
	raw, _ := json.Marshal([]any{r, *stored})
	if strings.Contains(string(raw), "private") || strings.Contains(string(raw), "refresh") {
		t.Fatal("credential escaped metadata")
	}
	in.Action = "renew-status"
	in.Session = nil
	in.Receipt = r
	status, e := s.agentSessionCustody(ctx, id, in)
	if e != nil || status.State != "sealed" {
		t.Fatal(status, e)
	}
	in.Action = "reseal"
	if _, e = s.agentSessionCustody(ctx, id, in); e != nil {
		t.Fatal(e)
	}
	if strings.Count(strings.Join(*events, ","), "reseal") != 1 {
		t.Fatal("replay repeated session write")
	}
}
func TestRenewalRejectsStaleRevisionAndAlteredApproval(t *testing.T) {
	for _, kind := range []string{"revision", "expiry", "oldhash", "actor", "target", "key", "password"} {
		t.Run(kind, func(t *testing.T) {
			s, id, in, _, events := renewalFixture(t)
			p, e := s.agentSessionCustody(context.Background(), id, in)
			if e != nil {
				t.Fatal(e)
			}
			in.Action = "renew-reserve"
			in.Receipt = p
			switch kind {
			case "revision":
				in.Receipt.Revision = "other"
			case "expiry":
				in.Receipt.Expires = in.Receipt.Expires.Add(time.Second)
			case "oldhash":
				in.Receipt.PreviousPlanHash = strings.Repeat("b", 64)
			case "actor":
				id.Subject = "other"
			case "target":
				in.Target.Email = "other@re8ch.com"
			case "key":
				in.Target.Key = "other"
			case "password":
				in.Target.LoginMethod = "password"
			}
			if _, e = s.agentSessionCustody(context.Background(), id, in); e == nil || len(*events) != 0 {
				t.Fatal("altered approval accepted", e)
			}
		})
	}
}
func TestRenewalFailureRollbackBeforeNewLogoutAndCancel(t *testing.T) {
	s, id, in, stored, events := renewalFixture(t)
	ctx := context.Background()
	p, _ := s.agentSessionCustody(ctx, id, in)
	in.Action = "renew-reserve"
	in.Receipt = p
	r, e := s.agentSessionCustody(ctx, id, in)
	if e != nil {
		t.Fatal(e)
	}
	agentCustodySink = func(_ context.Context, a string, _ agentCustodyTarget, _ agentCustodyReceipt, _ *agentCustodySession) error {
		*events = append(*events, a)
		if a == "reseal" {
			return errors.New("private-marker")
		}
		return nil
	}
	in.Action = "reseal"
	in.Receipt = r
	in.Session = &agentCustodySession{Access: "new-private", Refresh: "new-refresh", ExpiresIn: 3600}
	if _, e = s.agentSessionCustody(ctx, id, in); e == nil || strings.Contains(e.Error(), "private-marker") {
		t.Fatal("failure not sanitized")
	}
	if strings.Join(*events, ",") != "reseal,renew-rollback,logout-new" {
		t.Fatal(*events)
	}
	var rec agentCustodyRecord
	_ = json.Unmarshal([]byte((*stored)["data"].(map[string]string)["record"]), &rec)
	in.Action = "renew-cancel"
	in.Session = nil
	in.Receipt = rec.Receipt
	in.Receipt.Revision = asString(object((*stored)["metadata"]), "resourceVersion")
	cancel, e := s.agentSessionCustody(ctx, id, in)
	if e != nil || cancel.State != "cancelled" {
		t.Fatal(cancel, e)
	}
	in.Receipt = cancel
	if _, e = s.agentSessionCustody(ctx, id, in); e != nil {
		t.Fatal("cancel replay", e)
	}
}
func TestRenewalLostFinalCASResponseDoesNotLogoutLiveSession(t *testing.T) {
	s, id, in, _, events := renewalFixture(t)
	ctx := context.Background()
	p, _ := s.agentSessionCustody(ctx, id, in)
	in.Action = "renew-reserve"
	in.Receipt = p
	r, e := s.agentSessionCustody(ctx, id, in)
	if e != nil {
		t.Fatal(e)
	}
	native := agentCustodyKube
	lost := false
	agentCustodyKube = func(c context.Context, m, path string, v any) (map[string]any, error) {
		out, e := native(c, m, path, v)
		if m == http.MethodPut && !lost && renewalStoredState(v) == "sealed" {
			lost = true
			return nil, errors.New("response lost after commit")
		}
		return out, e
	}
	in.Action = "reseal"
	in.Receipt = r
	in.Session = &agentCustodySession{Access: "new-private", Refresh: "new-refresh", ExpiresIn: 3600}
	r, e = s.agentSessionCustody(ctx, id, in)
	if e != nil || r.State != "sealed" || !lost {
		t.Fatal(r, e)
	}
	if strings.Contains(strings.Join(*events, ","), "rollback") || strings.Contains(strings.Join(*events, ","), "logout-new") {
		t.Fatal("revoked committed session", *events)
	}
}
func TestRenewalExpiredReceiptAndCancelRestoreOriginal(t *testing.T) {
	s, id, in, stored, _ := renewalFixture(t)
	var old agentCustodyRecord
	_ = json.Unmarshal([]byte((*stored)["data"].(map[string]string)["record"]), &old)
	old.Receipt.State = "revoked"
	old.Receipt.Expires = time.Now().Add(-time.Minute)
	raw, _ := json.Marshal(old)
	(*stored)["data"] = map[string]string{"record": string(raw)}
	in.Receipt = old.Receipt
	p, e := s.agentSessionCustody(context.Background(), id, in)
	if e != nil {
		t.Fatal(e)
	}
	in.Action = "renew-reserve"
	in.Receipt = p
	r, e := s.agentSessionCustody(context.Background(), id, in)
	if e != nil {
		t.Fatal(e)
	}
	in.Action = "renew-cancel"
	in.Receipt = r
	r, e = s.agentSessionCustody(context.Background(), id, in)
	if e != nil || r.State != "cancelled" {
		t.Fatal(r, e)
	}
	var restored agentCustodyRecord
	_ = json.Unmarshal([]byte((*stored)["data"].(map[string]string)["record"]), &restored)
	if restored.Target.Key != old.Target.Key || restored.Receipt.PlanHash != old.Receipt.PlanHash || restored.Receipt.State != "revoked" {
		t.Fatal("cancel replaced previous authority")
	}
}

func renewalStoredState(v any) string {
	var r agentCustodyRecord
	_ = json.Unmarshal([]byte(v.(map[string]any)["data"].(map[string]string)["record"]), &r)
	return r.Receipt.State
}
func TestRenewalRestoredOldSessionStillRevokesNewWhenPendingCleanupFails(t *testing.T) {
	s, id, in, _, events := renewalFixture(t)
	ctx := context.Background()
	p, _ := s.agentSessionCustody(ctx, id, in)
	in.Action = "renew-reserve"
	in.Receipt = p
	r, e := s.agentSessionCustody(ctx, id, in)
	if e != nil {
		t.Fatal(e)
	}
	agentCustodySink = func(_ context.Context, a string, _ agentCustodyTarget, _ agentCustodyReceipt, _ *agentCustodySession) error {
		*events = append(*events, a)
		if a == "reseal" {
			return errors.New("partial upload")
		}
		if a == "renew-rollback" {
			return agentRenewalRestoredError{}
		}
		return nil
	}
	in.Action = "reseal"
	in.Receipt = r
	in.Session = &agentCustodySession{Access: "new-private", Refresh: "new-refresh", ExpiresIn: 3600}
	if _, e = s.agentSessionCustody(ctx, id, in); e == nil {
		t.Fatal("cleanup failure hidden")
	}
	if strings.Join(*events, ",") != "reseal,renew-rollback,logout-new" {
		t.Fatal(*events)
	}
}
func TestRenewalStatusRetriesOldBackupLogoutWithoutNewLogin(t *testing.T) {
	s, id, in, stored, events := renewalFixture(t)
	ctx := context.Background()
	p, _ := s.agentSessionCustody(ctx, id, in)
	in.Action = "renew-reserve"
	in.Receipt = p
	r, e := s.agentSessionCustody(ctx, id, in)
	if e != nil {
		t.Fatal(e)
	}
	first := true
	agentCustodySink = func(_ context.Context, a string, _ agentCustodyTarget, _ agentCustodyReceipt, _ *agentCustodySession) error {
		*events = append(*events, a)
		if a == "renew-complete" && first {
			first = false
			return errors.New("old logout temporarily unavailable")
		}
		return nil
	}
	in.Action = "reseal"
	in.Receipt = r
	in.Session = &agentCustodySession{Access: "new-private", Refresh: "new-refresh", ExpiresIn: 3600}
	r, e = s.agentSessionCustody(ctx, id, in)
	if e != nil || r.State != "sealed" {
		t.Fatal(r, e)
	}
	var rec agentCustodyRecord
	_ = json.Unmarshal([]byte((*stored)["data"].(map[string]string)["record"]), &rec)
	if rec.Previous == nil {
		t.Fatal("lost durable old-backup cleanup intent")
	}
	in.Action = "renew-status"
	in.Session = nil
	in.Receipt = r
	r, e = s.agentSessionCustody(ctx, id, in)
	if e != nil || r.State != "sealed" {
		t.Fatal(r, e)
	}
	_ = json.Unmarshal([]byte((*stored)["data"].(map[string]string)["record"]), &rec) // decode a fresh value; omitted fields otherwise retain prior pointers
	var final agentCustodyRecord
	_ = json.Unmarshal([]byte((*stored)["data"].(map[string]string)["record"]), &final)
	if final.Previous != nil || strings.Count(strings.Join(*events, ","), "reseal") != 1 {
		t.Fatal("cleanup replay rewrote new session", *events)
	}
}
func TestRenewalCompensationSurvivesDisconnectedCaller(t *testing.T) {
	for _, phase := range []string{"sink", "proven-final-cas"} {
		t.Run(phase, func(t *testing.T) {
			s, id, in, _, events := renewalFixture(t)
			ctx, cancel := context.WithCancel(context.Background())
			defer cancel()
			p, _ := s.agentSessionCustody(ctx, id, in)
			in.Action = "renew-reserve"
			in.Receipt = p
			r, e := s.agentSessionCustody(ctx, id, in)
			if e != nil {
				t.Fatal(e)
			}
			native := agentCustodyKube
			failed := false
			agentCustodyKube = func(c context.Context, m, path string, v any) (map[string]any, error) {
				if phase == "proven-final-cas" && m == http.MethodPut && renewalStoredState(v) == "sealed" && !failed {
					failed = true
					return nil, errors.New("CAS failed before write")
				}
				out, e := native(c, m, path, v)
				if phase == "proven-final-cas" && failed && m == http.MethodGet {
					cancel()
				}
				if c.Err() != nil && m == http.MethodPut {
					t.Error("recovery metadata reused cancelled context")
				}
				return out, e
			}
			var cleanupContext context.Context
			agentCustodySink = func(c context.Context, a string, _ agentCustodyTarget, _ agentCustodyReceipt, _ *agentCustodySession) error {
				*events = append(*events, a)
				if a == "reseal" && phase == "sink" {
					cancel()
					return context.Canceled
				}
				if a == "renew-rollback" {
					if c.Err() != nil {
						t.Error("rollback context cancelled")
					}
					deadline, ok := c.Deadline()
					if !ok || time.Until(deadline) > 60*time.Second {
						t.Error("unbounded cleanup")
					}
					cleanupContext = c
				}
				return nil
			}
			agentCustodyLogoutIssued = func(c context.Context, _ agentCustodyTarget, _ agentCustodySession) error {
				if c.Err() != nil || c != cleanupContext {
					t.Error("logout did not share live bounded cleanup")
				}
				*events = append(*events, "logout-new")
				return nil
			}
			in.Action = "reseal"
			in.Receipt = r
			in.Session = &agentCustodySession{Access: "new-private", Refresh: "new-refresh", ExpiresIn: 3600}
			if _, e = s.agentSessionCustody(ctx, id, in); e == nil {
				t.Fatal("expected recovery")
			}
			if strings.Join(*events, ",") != "reseal,renew-rollback,logout-new" {
				t.Fatal(*events)
			}
		})
	}
}
