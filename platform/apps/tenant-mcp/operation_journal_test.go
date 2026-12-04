package main

import (
	"context"
	"errors"
	"testing"
	"time"
)

func journalContext(tenant, subject string, service bool) context.Context {
	return context.WithValue(context.Background(), identityKey{}, identity{Tenant: tenant, OrganizationRef: tenant, Subject: subject, Service: service})
}
func sandboxOperation(tenant string) operationCommand {
	return operationCommand{Version: 1, Action: "service_instance_suspend", ResourceRef: "service://" + tenant + "/sandbox", ServiceClass: "sandbox.runtime.v1", Precondition: operationPrecondition{UID: "11111111-1111-4111-8111-111111111111", Generation: 2}}
}
func TestOperationCommandRejectsUnboundedOrCrossTenantPayloads(t *testing.T) {
	for _, change := range []func(*operationCommand){
		func(c *operationCommand) { c.Version = 2 }, func(c *operationCommand) { c.Action = "service_instance_create" },
		func(c *operationCommand) { c.ServiceClass = "registry.harbor.v1" }, func(c *operationCommand) { c.Parameters = map[string]any{"token": "must-not-persist"} },
		func(c *operationCommand) { c.ResourceRef = "service://other/sandbox" }, func(c *operationCommand) { c.ResourceRef = "service://acme/not.a-label" }, func(c *operationCommand) { c.Precondition.Generation = 0 },
		func(c *operationCommand) { c.Precondition.UID = "not-a-uid" },
	} {
		c := sandboxOperation("acme")
		change(&c)
		if _, _, _, err := normalizeOperationCommand("acme", c); err == nil {
			t.Fatal("invalid command accepted", c)
		}
	}
	a, raw, hash, err := normalizeOperationCommand("acme", sandboxOperation("acme"))
	if err != nil {
		t.Fatal(err)
	}
	a.Parameters = map[string]any{}
	_, sameRaw, sameHash, err := normalizeOperationCommand("acme", a)
	if err != nil || hash != sameHash || string(raw) != string(sameRaw) {
		t.Fatal("nil and empty parameters have different canonical identities")
	}
	a.Precondition.Generation++
	_, _, differentHash, _ := normalizeOperationCommand("acme", a)
	if hash == differentHash {
		t.Fatal("precondition missing from request identity")
	}
	a = sandboxOperation("acme")
	a.Action = "service_instance_delete"
	_, _, differentHash, _ = normalizeOperationCommand("acme", a)
	if hash == differentHash {
		t.Fatal("action missing from request identity")
	}
}
func TestJournalRequiresTrustedIdentityAndBoundedLease(t *testing.T) {
	for _, ctx := range []context.Context{context.Background(), context.WithValue(context.Background(), identityKey{}, identity{Tenant: "acme", Subject: "human"})} {
		if _, err := journalIdentity(ctx, false); !errors.Is(err, errJournalIdentity) {
			t.Fatal(err)
		}
	}
	if _, err := journalIdentity(journalContext("acme", "human", false), true); !errors.Is(err, errJournalIdentity) {
		t.Fatal("human became execution worker", err)
	}
	for _, ttl := range []time.Duration{0, time.Millisecond, 301 * time.Second} {
		if _, err := journalLeaseDuration(ttl); err == nil {
			t.Fatal("unbounded lease", ttl)
		}
	}
}
