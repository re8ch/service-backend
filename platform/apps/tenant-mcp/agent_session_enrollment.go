package main

import (
	"context"
	"errors"
	"net/http"
)

// Only the independent receiver sets this marker, never an HTTP caller.
// Its configured targets belong to the existing writer and are exclusions.
type ordinaryEnrollmentOnly struct{}

func independentEnrollment(ctx context.Context) context.Context {
	return context.WithValue(ctx, ordinaryEnrollmentOnly{}, true)
}

func independentReceiver(ctx context.Context) bool {
	return ctx.Value(ordinaryEnrollmentOnly{}) == true
}

const custodyInstances = "/apis/tenancy.re8ch.com/v1alpha1/namespaces/re8ch-default/tenantserviceinstances"

// Only ordinary UserHub sessions can opt into dynamic discovery. Admin-owner,
// model and network operations keep their own exact target restrictions.
func ordinaryCustodyTarget(ctx context.Context, t agentCustodyTarget, ready bool) (agentCustodyBoundary, error) {
	return validateCustodyBoundary(ctx, t, ready, true)
}

func liveCustodyInstances(ctx context.Context) ([]any, error) {
	v, err := agentCustodyKube(ctx, http.MethodGet, custodyInstances, nil)
	items, ok := v["items"].([]any)
	if err != nil || !ok || asString(object(v["metadata"]), "continue") != "" {
		return nil, errors.New("incomplete custody inventory")
	}
	return items, nil
}

// The explicit admin-approved identity plan pairs two independently resolved
// resources. Names are lookup keys only and never constitute ownership.
func discoverOrdinaryBoundary(ctx context.Context, t agentCustodyTarget, configured []agentCustodyBoundary) (agentCustodyBoundary, error) {
	bad := errors.New("ordinary session target unavailable")
	if !t.Managed || t.Tenant != "re8ch" || t.LoginMethod != "one-time-link" || t.Email == "" || t.SandboxID == "" || !organizationUser.MatchString(t.UID) || !organizationUser.MatchString(t.UserID) || managedAdminAgentSubjects[t.UserID] {
		return agentCustodyBoundary{}, bad
	}
	for _, b := range configured {
		if b.Target.UserID == t.UserID || b.Target.SandboxID == t.SandboxID || b.Target.Email == t.Email {
			return agentCustodyBoundary{}, bad
		}
	}
	items, err := liveCustodyInstances(ctx)
	if err != nil {
		return agentCustodyBoundary{}, err
	}
	b := agentCustodyBoundary{Target: t}
	for _, raw := range items {
		v := object(raw)
		spec, meta := object(v["spec"]), object(v["metadata"])
		if spec["tenantRef"] != t.Tenant {
			continue
		}
		name := asString(meta, "name")
		switch spec["serviceClass"] {
		case "sandbox.runtime.v1":
			if meta["uid"] == t.UID {
				if b.Name != "" || !kubernetesName.MatchString(name) {
					return agentCustodyBoundary{}, bad
				}
				b.Name = name
			}
		case "collaboration.stalwart.v1":
			if object(spec["parameters"])["identityUserRef"] == t.UserID && object(object(v["status"])["access"])["email"] == t.Email {
				if b.Mailbox != "" || !kubernetesName.MatchString(name) {
					return agentCustodyBoundary{}, bad
				}
				b.Mailbox = name
			}
		}
	}
	if b.Name == "" || b.Mailbox == "" || b.Name == b.Mailbox {
		return agentCustodyBoundary{}, bad
	}
	return b, nil
}

// A receiver must never acquire write access to unrelated tenant ConfigMaps.
func receiptNamespace(ctx context.Context) string {
	if independentReceiver(ctx) {
		return "re8ch-agent-receipts"
	}
	return "re8ch-default"
}

func receiptCollection(ctx context.Context) string {
	return "/api/v1/namespaces/" + receiptNamespace(ctx) + "/configmaps"
}
