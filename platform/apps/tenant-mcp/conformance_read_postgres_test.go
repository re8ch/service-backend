package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"sync"
	"testing"
	"time"
)

func conformanceContext(id identity) context.Context {
	return context.WithValue(context.Background(), identityKey{}, id)
}
func conformanceHuman() identity {
	return identity{Tenant: "admin", OrganizationRef: "admin", Role: "admin", PlatformAdmin: true, Subject: "human-admin", Token: "fixture-only"}
}
func conformanceCommand() operationCommand {
	return operationCommand{Version: 2, Action: conformanceReadAction, ResourceRef: conformanceReadResource, ServiceClass: conformanceReadClass, Parameters: map[string]any{}, Precondition: operationPrecondition{"11111111-1111-4111-8111-111111111111", 2}, Conformance: &conformanceReadCommand{"platform", "re8ch", conformanceReadTarget, "sha256:" + stringRepeat("a", 64), expectedConformancePublication()}}
}
func stringRepeat(v string, n int) string {
	s := ""
	for i := 0; i < n; i++ {
		s += v
	}
	return s
}
func conformancePG(t *testing.T) (operationJournal, *sql.DB) {
	t.Helper()
	j, owner, _ := operationPostgresFixture(t)
	raw, err := os.ReadFile(filepath.Join("..", "..", "..", "operations", "supabase-billing", "tenant-conformance-read-journal.sql"))
	if err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 2; i++ {
		if _, err = owner.Exec(string(raw)); err != nil {
			t.Fatal(err)
		}
	}
	return j, owner
}
func TestConformanceAdminCannotBeInferredFromCallerFields(t *testing.T) {
	for _, alter := range []func(*identity){func(i *identity) { i.Service = true }, func(i *identity) { i.Subject = "" }, func(i *identity) { i.Tenant = "re8ch" }, func(i *identity) { i.OrganizationRef = "re8ch" }, func(i *identity) { i.Role = "operator" }, func(i *identity) { i.PlatformAdmin = false }} {
		id := conformanceHuman()
		alter(&id)
		if _, err := conformanceAdmin(conformanceContext(id)); err == nil {
			t.Fatal("unverified platform scope accepted")
		}
	}
	if _, err := conformanceAdmin(conformanceContext(conformanceHuman())); err != nil {
		t.Fatal(err)
	}
}
func TestConformancePostgresAtomicAdmissionIsolationAndV1Compatibility(t *testing.T) {
	j, owner := conformancePG(t)
	ctx := conformanceContext(conformanceHuman())
	command := conformanceCommand()
	const n = 16
	receipts := make(chan operationReceipt, n)
	errs := make(chan error, n)
	var wg sync.WaitGroup
	for i := 0; i < n; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			r, _, err := conformanceAdmit(j, ctx, "read-unique-key", command)
			receipts <- r
			errs <- err
		}()
	}
	wg.Wait()
	close(receipts)
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatal(err)
		}
	}
	var op string
	for r := range receipts {
		if op != "" && op != r.OperationID {
			t.Fatal("concurrent duplicate admission")
		}
		op = r.OperationID
	}
	if journalCount(t, owner, "operation_intents", "admin") != 1 || journalCount(t, owner, "operation_events", "admin") != 1 {
		t.Fatal("admission not atomic")
	}
	changed := conformanceCommand()
	changed.Precondition.Generation++
	if _, _, err := conformanceAdmit(j, ctx, "read-unique-key", changed); !errors.Is(err, errJournalConflict) {
		t.Fatal(err)
	}
	id := conformanceHuman()
	id.PlatformAdmin = false
	if _, _, err := j.admit(conformanceContext(id), "different-key", command); err == nil {
		t.Fatal("foundation admitted unauthorised platform command")
	}
	if _, err := j.claim(journalContext("admin", "worker", true), time.Minute); !errors.Is(err, errJournalLease) {
		t.Fatal("old worker consumed v2", err)
	}
	old := sandboxOperation("acme")
	_, raw, hash, err := normalizeOperationCommand("acme", old)
	if err != nil {
		t.Fatal(err)
	}
	const original = `{"version":1,"action":"service_instance_suspend","resourceRef":"service://acme/sandbox","serviceClass":"sandbox.runtime.v1","parameters":{},"precondition":{"uid":"11111111-1111-4111-8111-111111111111","generation":2}}`
	if string(raw) != original || hash == "" {
		t.Fatal("v1 canonical identity changed", string(raw))
	}
	if _, _, err = j.admit(journalContext("acme", "human", false), "original-v1-key", old); err != nil {
		t.Fatal(err)
	}
	l, err := j.claim(journalContext("acme", "old-worker", true), time.Minute)
	if err != nil || l.Command.Version != 1 {
		t.Fatal(err)
	}
	if err = j.outcome(journalContext("acme", "old-worker", true), l, "Succeeded", "OBSERVATION_CONFIRMED"); err != nil {
		t.Fatal(err)
	}
}
func TestConformancePostgresOneDispatchAndUnknownOnlyReconciles(t *testing.T) {
	j, owner := conformancePG(t)
	ctx := conformanceContext(conformanceHuman())
	r, _, err := conformanceAdmit(j, ctx, "read-dispatch-key", conformanceCommand())
	if err != nil {
		t.Fatal(err)
	}
	l, err := j.claimConformanceRead(ctx, r.OperationID, time.Minute)
	if err != nil || l.Mode != "Execute" {
		t.Fatal(err)
	}
	if _, err = j.conformanceRuntimeGrant(ctx, r.OperationID, true); err == nil {
		t.Fatal("unprepared effect was authorised")
	}
	if err = j.outcome(ctx, l, "Succeeded", "OBSERVATION_CONFIRMED"); err == nil {
		t.Fatal("v2 completed without server-owned provider readback")
	}
	if err = j.stage(ctx, l, "DISPATCHING"); err != nil {
		t.Fatal(err)
	}
	const n = 12
	out := make(chan string, n)
	fail := make(chan error, n)
	var wg sync.WaitGroup
	for i := 0; i < n; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			g, e := j.conformanceRuntimeGrant(ctx, r.OperationID, true)
			if e == nil {
				out <- g["mode"].(string)
			}
			fail <- e
		}()
	}
	wg.Wait()
	close(out)
	close(fail)
	for e := range fail {
		if e != nil {
			t.Fatal(e)
		}
	}
	exec := 0
	for mode := range out {
		if mode == "Execute" {
			exec++
		}
	}
	if exec != 1 {
		t.Fatal("dispatch grant was replayed", exec)
	}
	id := conformanceHuman()
	id.Subject = "another-admin"
	if _, err = j.conformanceRuntimeGrant(conformanceContext(id), r.OperationID, true); err == nil {
		t.Fatal("lease owner bypass")
	}
	if _, err = owner.Exec(`UPDATE tenant_runtime.operation_intents SET lease_expires_at=clock_timestamp()-interval '1 second' WHERE operation_id=$1`, r.OperationID); err != nil {
		t.Fatal(err)
	}
	if err = j.outcome(ctx, l, "Succeeded", "OBSERVATION_CONFIRMED"); !errors.Is(err, errJournalLease) {
		t.Fatal("expired lease completed", err)
	}
	next, err := j.claimConformanceRead(ctx, r.OperationID, time.Minute)
	if err != nil || next.Mode != "Reconcile" {
		t.Fatal("lost lease recreated effect", err)
	}
	if err = j.stage(ctx, next, "DISPATCHING"); err == nil {
		t.Fatal("reconciliation dispatched")
	}
	grant, err := j.conformanceRuntimeGrant(ctx, r.OperationID, true)
	if err != nil || grant["mode"] != "Reconcile" {
		t.Fatal(err)
	}
	if err = j.outcome(ctx, next, "ReconciliationRequired", "EFFECT_UNKNOWN"); err != nil {
		t.Fatal(err)
	}
	retry, err := j.claimConformanceRead(ctx, r.OperationID, time.Minute)
	if err != nil || retry.Mode != "Reconcile" {
		t.Fatal(err)
	}
}
func TestConformancePostgresDDLRejectsUnboundedOrWrongScopeCommands(t *testing.T) {
	j, owner := conformancePG(t)
	ctx := conformanceContext(conformanceHuman())
	r, _, err := conformanceAdmit(j, ctx, "ddl-read-key", conformanceCommand())
	if err != nil {
		t.Fatal(err)
	}
	var raw string
	if err = owner.QueryRow(`SELECT command_json::text FROM tenant_runtime.operation_intents WHERE operation_id=$1`, r.OperationID).Scan(&raw); err != nil {
		t.Fatal(err)
	}
	var c map[string]any
	if json.Unmarshal([]byte(raw), &c) != nil {
		t.Fatal("invalid fixture")
	}
	for _, change := range []func(map[string]any){func(v map[string]any) { v["parameters"] = map[string]any{"token": "fixture-not-a-real-secret"} }, func(v map[string]any) { v["action"] = "mutation" }, func(v map[string]any) { v["status"] = "Succeeded" }, func(v map[string]any) { object(v["conformance"])["clusterRef"] = "other" }} {
		var v map[string]any
		json.Unmarshal([]byte(raw), &v)
		change(v)
		b, _ := json.Marshal(v)
		var valid bool
		if err = owner.QueryRow(`SELECT ($1::jsonb)::text IS NOT NULL`, string(b)).Scan(&valid); err != nil {
			t.Fatal(err)
		}
		// Existing immutable trigger additionally rejects updates; inspect the named
		// CHECK itself against the altered value to prove its typed boundary.
		tx, _ := owner.Begin()
		tx.Exec(`ALTER TABLE tenant_runtime.operation_intents DISABLE TRIGGER operation_intents_immutable_command`)
		_, err = tx.Exec(`UPDATE tenant_runtime.operation_intents SET command_json=$1::jsonb WHERE operation_id=$2`, string(b), r.OperationID)
		tx.Rollback()
		if err == nil {
			t.Fatal("DDL accepted invalid command")
		}
	}
}

func conformanceAdmit(j operationJournal, ctx context.Context, key string, c operationCommand) (operationReceipt, bool, error) {
	return j.admitObserved(ctx, key, c, "7")
}
