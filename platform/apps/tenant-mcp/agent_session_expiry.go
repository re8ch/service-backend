package main

import (
	"context"
	"encoding/json"
	"errors"
	"log"
	"net/http"
	"os"
	"time"
)

// The original receipt authorizes expiry cleanup. This worker never obtains a
// human bearer or issues a session; it reads exact records for configured and live runtimes.
func (s *server) runAgentCustodyExpiry(ctx context.Context) {
	var boundaries []agentCustodyBoundary
	if json.Unmarshal([]byte(os.Getenv("AGENT_SESSION_CUSTODY_TARGETS")), &boundaries) != nil {
		return
	}
	sweep := func() {
		inventoryCtx, done := context.WithTimeout(ctx, 10*time.Second)
		items, err := liveCustodyInstances(inventoryCtx)
		done()
		if err != nil {
			log.Print("dynamic custody expiry inventory unavailable")
		}
		for _, b := range ownedExpiryTargets(ctx, boundaries, items) {
			if !organizationUser.MatchString(b.Target.UID) {
				continue
			}
			attempt, cancel := context.WithTimeout(ctx, 90*time.Second)
			err := s.expireAgentCustody(attempt, b.Target.UID, time.Now().UTC())
			cancel()
			if err != nil {
				log.Print("agent custody expiry cleanup requires recovery")
			}
		}
	}
	sweep()
	ticker := time.NewTicker(30 * time.Second)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			sweep()
		}
	}
}
func (s *server) expireAgentCustody(ctx context.Context, uid string, now time.Time) error {
	value, err := agentCustodyKube(ctx, http.MethodGet, "/api/v1/namespaces/re8ch-default/configmaps/agent-session-"+uid, nil)
	if err != nil {
		var status kubeResponseError
		if errors.As(err, &status) && status.Status == 404 {
			return nil
		}
		return errors.New("expiry metadata unavailable")
	}
	var record agentCustodyRecord
	if json.Unmarshal([]byte(asString(object(value["data"]), "record")), &record) != nil || record.Target.UID != uid || record.Actor == "" || record.Receipt.Expires.After(now) {
		return nil
	}
	// Subject binds the existing approval only. Service=true distinguishes the
	// scheduled executor from the human who approved the original reservation.
	_, err = s.agentSessionCustody(ctx, identity{Subject: record.Actor, Service: true}, agentCustodyInput{Action: "revoke", Target: record.Target, Receipt: record.Receipt})
	return err
}

// Discover after restarts without listing unrelated ConfigMaps. A missing or
// incomplete inventory must not suppress cleanup of configured targets.
func expiryTargets(configured []agentCustodyBoundary, items []any) []agentCustodyBoundary {
	return ownedExpiryTargets(context.Background(), configured, items)
}

func ownedExpiryTargets(ctx context.Context, configured []agentCustodyBoundary, items []any) []agentCustodyBoundary {
	var out []agentCustodyBoundary
	if !independentReceiver(ctx) {
		out = append(out, configured...)
	} else if len(configured) == 0 {
		return nil
	}
	seen := map[string]bool{}
	for _, b := range configured {
		seen[b.Target.UID] = true
	}
	for _, raw := range items {
		v := object(raw)
		spec, meta := object(v["spec"]), object(v["metadata"])
		uid := asString(meta, "uid")
		if spec["tenantRef"] == "re8ch" && spec["serviceClass"] == "sandbox.runtime.v1" && organizationUser.MatchString(uid) && !seen[uid] {
			seen[uid] = true
			out = append(out, agentCustodyBoundary{Target: agentCustodyTarget{UID: uid}})
		}
	}
	return out
}
