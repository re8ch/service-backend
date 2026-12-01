package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"time"
)

func sameAgentCustodyOwner(a, b agentCustodyTarget) bool {
	return a.UserID == b.UserID && a.Email == b.Email && a.Tenant == b.Tenant && a.UID == b.UID && a.SandboxID == b.SandboxID && a.Managed && b.Managed
}
func sameRenewal(a, b agentCustodyReceipt) bool {
	return a.PlanHash == b.PlanHash && a.Ref == b.Ref && a.Expires.Equal(b.Expires) && a.PreviousRevision == b.PreviousRevision && a.PreviousPlanHash == b.PreviousPlanHash && a.PreviousExpiresAt.Equal(b.PreviousExpiresAt)
}
func renewalHash(actor string, t agentCustodyTarget, r agentCustodyReceipt) string {
	// The native K8s revision is part of the approval, not a caller-supplied lock.
	t.Apply = false
	t.PlanHash = ""
	t.Action = "renew"
	r.State = "planned"
	r.PlanHash = ""
	r.Revision = r.PreviousRevision
	raw, _ := json.Marshal(struct {
		Actor   string
		Target  agentCustodyTarget
		Receipt agentCustodyReceipt
	}{actor, t, r})
	sum := sha256.Sum256(raw)
	return hex.EncodeToString(sum[:])
}
func (s *server) agentSessionRenewCustody(ctx context.Context, actor identity, in agentCustodyInput) (agentCustodyReceipt, error) {
	bad := errors.New("renewal custody boundary mismatch")
	if actor.Service || in.Target.Action != "renew" || in.Target.Key == "" || len(in.Target.Key) > 128 || (in.Target.LoginMethod != "" && in.Target.LoginMethod != "one-time-link") {
		return agentCustodyReceipt{}, bad
	}
	path := "/api/v1/namespaces/re8ch-default/configmaps/agent-session-" + in.Target.UID
	current, err := agentCustodyKube(ctx, http.MethodGet, path, nil)
	if err != nil {
		return agentCustodyReceipt{}, bad
	}
	var rec agentCustodyRecord
	if json.Unmarshal([]byte(asString(object(current["data"]), "record")), &rec) != nil || rec.Actor != actor.Subject || !sameAgentCustodyOwner(rec.Target, in.Target) {
		return agentCustodyReceipt{}, bad
	}
	rv := asString(object(current["metadata"]), "resourceVersion")
	if rv == "" {
		return agentCustodyReceipt{}, bad
	}
	now := time.Now().UTC()
	receipt := in.Receipt
	validRef := "credential://agent-session/" + in.Target.UID
	if receipt.Ref != validRef || len(receipt.PlanHash) != 64 {
		return agentCustodyReceipt{}, bad
	}
	respond := func(r agentCustodyReceipt) agentCustodyReceipt { r.Revision = rv; return r }
	update := func() error {
		raw, _ := json.Marshal(rec)
		current["data"] = map[string]string{"record": string(raw)}
		next, e := agentCustodyKube(ctx, http.MethodPut, path, current)
		if e == nil {
			current = next
			rv = asString(object(next["metadata"]), "resourceVersion")
		}
		return e
	}

	compensate := func() {
		cleanup, cancel := context.WithTimeout(context.WithoutCancel(ctx), 60*time.Second)
		defer cancel()
		rollbackErr := agentCustodySink(cleanup, "renew-rollback", in.Target, rec.Receipt, nil)
		var restored agentRenewalRestoredError
		if (rollbackErr == nil || errors.As(rollbackErr, &restored)) && in.Session != nil {
			_ = agentCustodyLogoutIssued(cleanup, in.Target, *in.Session)
		}
		rec.Receipt.State = "recovery_required"
		requestCtx := ctx
		ctx = cleanup
		_ = update()
		ctx = requestCtx
	}
	if in.Action == "renew-status" {
		if in.Session != nil {
			return agentCustodyReceipt{}, bad
		}
		if rec.Target.Key == in.Target.Key && sameRenewal(rec.Receipt, receipt) {
			if rec.Receipt.State == "sealed" && rec.Previous != nil && agentCustodySink(ctx, "renew-complete", in.Target, rec.Receipt, nil) == nil {
				rec.Previous = nil
				_ = update()
			}
			return respond(rec.Receipt), nil
		}
		if rec.Cancelled != nil && sameRenewal(*rec.Cancelled, receipt) && receipt.PlanHash == renewalHash(actor.Subject, in.Target, receipt) {
			return respond(*rec.Cancelled), nil
		}
		return agentCustodyReceipt{}, bad
	}
	if in.Action == "renew-plan" {
		if in.Session != nil || rec.Previous != nil || in.Target.Key == rec.Target.Key || (rec.Receipt.State != "sealed" && !(rec.Receipt.State == "revoked" && !rec.Receipt.Expires.After(now))) || receipt.PlanHash != rec.Receipt.PlanHash || !receipt.Expires.Equal(rec.Receipt.Expires) {
			return agentCustodyReceipt{}, bad
		}
		next := agentCustodyReceipt{State: "planned", Ref: validRef, Expires: now.Add(time.Hour).Truncate(time.Second), Revision: rv, PreviousRevision: rv, PreviousPlanHash: rec.Receipt.PlanHash, PreviousExpiresAt: rec.Receipt.Expires}
		next.PlanHash = renewalHash(actor.Subject, in.Target, next)
		return next, nil
	}
	if receipt.PreviousRevision == "" || len(receipt.PreviousPlanHash) != 64 || receipt.PreviousExpiresAt.IsZero() || receipt.PlanHash != renewalHash(actor.Subject, in.Target, receipt) {
		return agentCustodyReceipt{}, bad
	}
	if in.Action == "renew-reserve" {
		if in.Session != nil || !receipt.Expires.After(now) || receipt.Expires.After(now.Add(time.Hour)) {
			return agentCustodyReceipt{}, bad
		}
		if rec.Target.Key == in.Target.Key && sameRenewal(rec.Receipt, receipt) {
			return respond(rec.Receipt), nil
		}
		if rec.Previous != nil || rv != receipt.PreviousRevision || receipt.Revision != rv || rec.Receipt.PlanHash != receipt.PreviousPlanHash || !rec.Receipt.Expires.Equal(receipt.PreviousExpiresAt) || (rec.Receipt.State != "sealed" && !(rec.Receipt.State == "revoked" && !rec.Receipt.Expires.After(now))) {
			return agentCustodyReceipt{}, bad
		}
		old := rec
		receipt.State = "reserved"
		rec = agentCustodyRecord{Target: in.Target, Actor: actor.Subject, Receipt: receipt, Previous: &old}
		if err = update(); err != nil {
			return agentCustodyReceipt{}, bad
		}
		return respond(rec.Receipt), nil
	}
	if in.Action == "renew-cancel" && rec.Cancelled != nil && sameRenewal(*rec.Cancelled, receipt) {
		return respond(*rec.Cancelled), nil
	}
	if rec.Target.Key != in.Target.Key || !sameRenewal(rec.Receipt, receipt) {
		return agentCustodyReceipt{}, bad
	}
	if in.Action == "renew-cancel" && rec.Cancelled != nil && sameRenewal(*rec.Cancelled, receipt) {
		return respond(*rec.Cancelled), nil
	}
	if rec.Receipt.State == "sealed" {
		if in.Action != "reseal" || in.Session != nil {
			return agentCustodyReceipt{}, bad
		}
		// A final CAS already succeeded: replay only cleans the old backup, never mints.
		if agentCustodySink(ctx, "renew-complete", in.Target, rec.Receipt, nil) == nil && rec.Previous != nil {
			rec.Previous = nil
			_ = update()
		}
		return respond(rec.Receipt), nil
	}
	if rec.Previous == nil || (in.Action != "renew-cancel" && receipt.Revision != rv) {
		return agentCustodyReceipt{}, bad
	}
	switch in.Action {
	case "reseal":
		if rec.Receipt.State != "reserved" || !receipt.Expires.After(now) || in.Session == nil || in.Session.Access == "" || in.Session.Refresh == "" || in.Session.ExpiresIn <= 0 {
			return agentCustodyReceipt{}, bad
		}
		user, e := agentCustodyVerifySession(ctx, s, in.Session.Access)
		if e != nil || user.Subject != in.Target.UserID {
			return agentCustodyReceipt{}, bad
		}
		rec.Receipt.State = "sealing"
		if update() != nil {
			return agentCustodyReceipt{}, bad
		}
		if agentCustodySink(ctx, "reseal", in.Target, rec.Receipt, in.Session) != nil {
			// Keep old native session and file; revoke only the new session.
			compensate()
			return agentCustodyReceipt{}, errors.New("renewal recovery required")
		}
		rec.Receipt.State = "sealed"
		if update() != nil {
			// A failed HTTP response does not prove the CAS failed. Never
			// revoke the new live session until exact readback proves absence.
			fresh, readErr := agentCustodyKube(ctx, http.MethodGet, path, nil)
			var observed agentCustodyRecord
			if readErr != nil || json.Unmarshal([]byte(asString(object(fresh["data"]), "record")), &observed) != nil || observed.Actor != actor.Subject || observed.Target.Key != in.Target.Key || !sameAgentCustodyOwner(observed.Target, in.Target) || !sameRenewal(observed.Receipt, receipt) {
				return agentCustodyReceipt{}, errors.New("renewal finalization requires recovery")
			}
			nextRV := asString(object(fresh["metadata"]), "resourceVersion")
			if observed.Receipt.State != "sealed" {
				if observed.Receipt.State == "sealing" && nextRV == rv {
					current = fresh
					rec = observed
					compensate()
				}
				return agentCustodyReceipt{}, errors.New("renewal finalization requires recovery")
			}
			current = fresh
			rec = observed
			rv = nextRV
		}
		// Old credentials are invalidated only after the durable new sealed CAS.
		if agentCustodySink(ctx, "renew-complete", in.Target, rec.Receipt, nil) == nil && rec.Previous != nil {
			rec.Previous = nil
			_ = update()
		}
		return respond(rec.Receipt), nil
	case "renew-cancel":
		if in.Session != nil || (rec.Receipt.State != "reserved" && rec.Receipt.State != "recovery_required") {
			return agentCustodyReceipt{}, bad
		}
		cleanup, cancel := context.WithTimeout(context.WithoutCancel(ctx), 60*time.Second)
		defer cancel()
		ctx = cleanup
		if agentCustodySink(ctx, "renew-rollback", in.Target, rec.Receipt, nil) != nil {
			return agentCustodyReceipt{}, bad
		}
		cancelled := rec.Receipt
		cancelled.State = "cancelled"
		old := *rec.Previous
		old.Cancelled = &cancelled
		rec = old
		if update() != nil {
			return agentCustodyReceipt{}, bad
		}
		return respond(cancelled), nil
	}
	return agentCustodyReceipt{}, bad
}
