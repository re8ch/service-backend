package main

import (
	"database/sql"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/google/uuid"
	"github.com/jackc/pgx/v5"
	"github.com/jackc/pgx/v5/stdlib"
)

// The opt-in endpoint must be disposable and loopback. Each test creates and
// drops its own database; never use a shared database or production credentials.
func operationPostgresFixture(t *testing.T) (operationJournal, *sql.DB, func() *sql.DB) {
	t.Helper()
	dsn := os.Getenv("OPERATION_JOURNAL_TEST_DSN")
	if dsn == "" {
		t.Skip("requires isolated loopback PostgreSQL")
	}
	cfg, err := pgx.ParseConfig(dsn)
	if err != nil {
		t.Fatal("invalid disposable PostgreSQL configuration")
	}
	if cfg.Host != "127.0.0.1" && cfg.Host != "localhost" && cfg.Host != "::1" {
		t.Fatal("journal tests require an isolated loopback endpoint")
	}
	admin := stdlib.OpenDB(*cfg)
	if err = admin.Ping(); err != nil {
		admin.Close()
		t.Fatal(err)
	}
	name := "operation_journal_test_" + strings.ReplaceAll(uuid.NewString(), "-", "")
	if _, err = admin.Exec(`CREATE DATABASE ` + pgx.Identifier{name}.Sanitize()); err != nil {
		admin.Close()
		t.Fatal(err)
	}
	t.Cleanup(func() {
		admin.Exec(`DROP DATABASE ` + pgx.Identifier{name}.Sanitize() + ` WITH (FORCE)`)
		admin.Close()
	})
	cfg.Database = name
	owner := stdlib.OpenDB(*cfg)
	t.Cleanup(func() { owner.Close() })
	exec := func(q string) {
		t.Helper()
		if _, err = owner.Exec(q); err != nil {
			t.Fatal(err)
		}
	}
	exec(`DO $$ BEGIN CREATE ROLE re8ch_billing_owner NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$;
 DO $$ BEGIN CREATE ROLE re8ch_billing_migrator NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$;
 DO $$ BEGIN CREATE ROLE billing_commerce_runtime NOLOGIN; EXCEPTION WHEN duplicate_object THEN NULL; END $$;
 GRANT re8ch_billing_owner TO re8ch_billing_migrator;`)
	exec(`GRANT CREATE ON DATABASE ` + pgx.Identifier{name}.Sanitize() + ` TO re8ch_billing_migrator`)
	for _, file := range []string{"tenant-runtime-state.sql", "tenant-operation-journal.sql", "tenant-operation-journal.sql"} {
		raw, err := os.ReadFile(filepath.Join("..", "..", "..", "operations", "supabase-billing", file))
		if err != nil {
			t.Fatal(err)
		}
		exec(string(raw))
		if file == "tenant-runtime-state.sql" {
			exec(`INSERT INTO tenant_runtime.operations(operation_id,tenant_ref,resource_ref,action,idempotency_key,request_hash,result_json,created_at) VALUES('before-migration','bootstrap-legacy','service://bootstrap-legacy/sandbox','old','before-migration','old','{"retained":true}','original-time')`)
		}
	}
	open := func() *sql.DB {
		t.Helper()
		c := cfg.Copy()
		c.RuntimeParams["role"] = "billing_commerce_runtime"
		c.RuntimeParams["search_path"] = "tenant_runtime,public"
		db := stdlib.OpenDB(*c)
		db.SetMaxOpenConns(24)
		if err := db.Ping(); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { db.Close() })
		return db
	}
	return operationJournal{db: open()}, owner, open
}
func journalCount(t *testing.T, db *sql.DB, table, tenant string) int {
	t.Helper()
	var n int
	if err := db.QueryRow(`SELECT count(*) FROM tenant_runtime.`+table+` WHERE tenant_ref=$1`, tenant).Scan(&n); err != nil {
		t.Fatal(err)
	}
	return n
}
func TestOperationJournalPostgresAdmissionAndLegacy(t *testing.T) {
	j, owner, _ := operationPostgresFixture(t)
	ctx := journalContext("acme", "human", false)
	command := sandboxOperation("acme")
	const n = 24
	receipts := make(chan operationReceipt, n)
	replays := make(chan bool, n)
	errs := make(chan error, n)
	start := make(chan struct{})
	var wg sync.WaitGroup
	for i := 0; i < n; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			<-start
			r, replay, err := j.admit(ctx, "concurrent-key", command)
			receipts <- r
			replays <- replay
			errs <- err
		}()
	}
	close(start)
	wg.Wait()
	close(receipts)
	close(replays)
	close(errs)
	for err := range errs {
		if err != nil {
			t.Fatal(err)
		}
	}
	id := ""
	for r := range receipts {
		if id != "" && id != r.OperationID {
			t.Fatal("multiple operations accepted")
		}
		id = r.OperationID
	}
	fresh := 0
	for replay := range replays {
		if !replay {
			fresh++
		}
	}
	if fresh != 1 {
		t.Fatal("not exactly one admission", fresh)
	}
	for _, table := range []string{"operations", "operation_intents", "operation_events"} {
		if journalCount(t, owner, table, "acme") != 1 {
			t.Fatal("non-atomic duplicate admission", table)
		}
	}
	changed := command
	changed.Action = "service_instance_delete"
	if _, _, err := j.admit(ctx, "concurrent-key", changed); !errors.Is(err, errJournalConflict) {
		t.Fatal("action changed under same key", err)
	}
	changed = command
	changed.Precondition.Generation++
	if _, _, err := j.admit(ctx, "concurrent-key", changed); !errors.Is(err, errJournalConflict) {
		t.Fatal("precondition changed under same key", err)
	}
	if _, _, err := j.admit(ctx, "interleaved-B", command); err != nil {
		t.Fatal(err)
	}
	r, replay, err := j.admit(ctx, "concurrent-key", command)
	if err != nil || !replay || r.OperationID != id {
		t.Fatal("A-B-A was not replayed", err)
	}
	if _, _, err := j.admit(ctx, "replay/合法-key", command); err != nil {
		t.Fatal("existing opaque key syntax rejected", err)
	}
	other := journalContext("other", "human", false)
	if _, err := j.get(other, id); !errors.Is(err, errJournalNotFound) {
		t.Fatal("cross-tenant operation lookup", err)
	}
	r2, _, err := j.admit(other, "concurrent-key", sandboxOperation("other"))
	if err != nil || r2.OperationID == id {
		t.Fatal("tenant key namespace conflated", err)
	}
	if _, err := owner.Exec(`INSERT INTO tenant_runtime.operations(operation_id,tenant_ref,resource_ref,action,idempotency_key,request_hash,result_json,created_at) VALUES('legacy','legacy','service://legacy/sandbox','old','legacy-key','old','{"legacy":true}','original-time')`); err != nil {
		t.Fatal(err)
	}
	legacyCtx := journalContext("legacy", "human", false)
	if _, _, err := j.admit(legacyCtx, "legacy-key", sandboxOperation("legacy")); !errors.Is(err, errJournalLegacy) {
		t.Fatal("legacy history invented", err)
	}
	if journalCount(t, owner, "operation_events", "legacy") != 0 || journalCount(t, owner, "operation_intents", "legacy") != 0 {
		t.Fatal("legacy history backfilled")
	}
	s := &server{ledger: runtimePostgres(j.db)}
	old, err := s.operationGet("legacy", "legacy")
	if err != nil || object(old["result"])["legacy"] != true || old["created_at"] != "original-time" {
		t.Fatal("legacy operation_get changed", old, err)
	}
	var v sql.NullInt64
	var admitted, updated sql.NullTime
	if err := owner.QueryRow(`SELECT journal_version,admitted_at,updated_at FROM tenant_runtime.operations WHERE operation_id='before-migration'`).Scan(&v, &admitted, &updated); err != nil || v.Valid || admitted.Valid || updated.Valid {
		t.Fatal("migration invented legacy history", err)
	}
	if _, err := owner.Exec(`UPDATE tenant_runtime.operations SET journal_version=1,actor_subject='invented',actor_kind='human',journal_state='Succeeded',admitted_at=clock_timestamp(),updated_at=clock_timestamp() WHERE operation_id='before-migration'`); err == nil {
		t.Fatal("legacy history upgraded by mutation")
	}
	newer, err := s.operationGet("acme", id)
	if err != nil || object(newer["result"])["operationId"] != id {
		t.Fatal("new receipt incompatible with operation_get", err)
	}
}
func TestOperationJournalPostgresConcurrentConflictAndRollback(t *testing.T) {
	j, owner, _ := operationPostgresFixture(t)
	ctx := journalContext("acme", "human", false)
	commands := []operationCommand{sandboxOperation("acme"), sandboxOperation("acme")}
	commands[1].Action = "service_instance_delete"
	start := make(chan struct{})
	results := make(chan error, 2)
	for _, c := range commands {
		go func(c operationCommand) { <-start; _, _, err := j.admit(ctx, "different-action", c); results <- err }(c)
	}
	close(start)
	good, bad := 0, 0
	for i := 0; i < 2; i++ {
		err := <-results
		if err == nil {
			good++
		} else if errors.Is(err, errJournalConflict) {
			bad++
		} else {
			t.Fatal(err)
		}
	}
	if good != 1 || bad != 1 {
		t.Fatal(good, bad)
	}
	_, err := owner.Exec(`CREATE FUNCTION tenant_runtime.reject_fixture_insert() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.tenant_ref='rollback' THEN RAISE EXCEPTION 'fixture rollback'; END IF; RETURN NEW; END $$;
 CREATE TRIGGER fixture_insert BEFORE INSERT ON tenant_runtime.operation_events FOR EACH ROW EXECUTE FUNCTION tenant_runtime.reject_fixture_insert()`)
	if err != nil {
		t.Fatal(err)
	}
	if _, _, err := j.admit(journalContext("rollback", "human", false), "rollback-key", sandboxOperation("rollback")); err == nil {
		t.Fatal("injected transaction failure accepted")
	}
	for _, table := range []string{"operations", "operation_intents", "operation_events"} {
		if journalCount(t, owner, table, "rollback") != 0 {
			t.Fatal("partial admission persisted", table)
		}
	}
}
func TestOperationJournalPostgresLeaseRecoveryAndUncertainty(t *testing.T) {
	j, owner, open := operationPostgresFixture(t)
	ctx := journalContext("acme", "human", false)
	worker := journalContext("acme", "worker-one", true)
	otherWorker := journalContext("acme", "worker-two", true)
	accepted, _, err := j.admit(ctx, "lease-recovery", sandboxOperation("acme"))
	if err != nil {
		t.Fatal(err)
	}
	l, err := j.claim(worker, time.Second)
	if err != nil || l.Mode != "Execute" || l.Receipt.OperationID != accepted.OperationID {
		t.Fatal(l, err)
	}
	if _, err := j.claim(otherWorker, time.Second); !errors.Is(err, errJournalLease) {
		t.Fatal("concurrent worker claimed active lease", err)
	}
	if err := j.stage(worker, l, "DISPATCHING"); err != nil {
		t.Fatal(err)
	}
	if _, err := owner.Exec(`SELECT pg_sleep(1.05)`); err != nil {
		t.Fatal(err)
	}
	for _, f := range []func() error{func() error { return j.outcome(worker, l, "Succeeded", "OBSERVATION_CONFIRMED") }, func() error { return j.stage(worker, l, "OBSERVING") }, func() error { _, e := j.renew(worker, l, time.Second); return e }} {
		if err := f(); !errors.Is(err, errJournalLease) {
			t.Fatal("expired worker retained authority", err)
		}
	}
	// A new process/pool can recover only by observing, even if the first worker
	// crashed after sending the effect but before recording any result.
	restarted := operationJournal{db: open()}
	l2, err := restarted.claim(otherWorker, 30*time.Second)
	if err != nil || l2.Mode != "Reconcile" || l2.Attempt != 2 {
		t.Fatal(l2, err)
	}
	if err := restarted.stage(otherWorker, l2, "DISPATCHING"); err == nil {
		t.Fatal("recovery resent original write")
	}
	if err := j.outcome(worker, l, "Failed", "PROVIDER_REJECTED"); !errors.Is(err, errJournalLease) {
		t.Fatal("replaced worker finalized", err)
	}
	wrong := l2
	wrong.Token = l.Token
	if err := j.stage(otherWorker, wrong, "OBSERVING"); !errors.Is(err, errJournalLease) {
		t.Fatal("stale token accepted", err)
	}
	if err := j.stage(journalContext("other", "worker-two", true), l2, "OBSERVING"); !errors.Is(err, errJournalLease) {
		t.Fatal("cross tenant lease accepted", err)
	}
	if _, err := j.renew(worker, l2, time.Second); !errors.Is(err, errJournalLease) {
		t.Fatal("different worker renewed lease", err)
	}
	if _, err := restarted.renew(otherWorker, l2, 30*time.Second); err != nil {
		t.Fatal(err)
	}
	if err := restarted.outcome(otherWorker, l2, "ReconciliationRequired", "EFFECT_UNKNOWN"); err != nil {
		t.Fatal(err)
	}
	r, err := j.get(ctx, accepted.OperationID)
	if err != nil || r.State != "ReconciliationRequired" {
		t.Fatal("uncertainty became failure", r, err)
	}
	var completed sql.NullTime
	if err := owner.QueryRow(`SELECT completed_at FROM tenant_runtime.operation_intents WHERE operation_id=$1`, r.OperationID).Scan(&completed); err != nil || completed.Valid {
		t.Fatal("uncertain operation marked complete", err)
	}
	l3, err := restarted.claim(otherWorker, 30*time.Second)
	if err != nil || l3.Mode != "Reconcile" || l3.Attempt != 3 {
		t.Fatal(l3, err)
	}
	if err := restarted.stage(otherWorker, l3, "OBSERVING"); err != nil {
		t.Fatal(err)
	}
	if err := restarted.outcome(otherWorker, l3, "Succeeded", "OBSERVATION_CONFIRMED"); err != nil {
		t.Fatal(err)
	}
	if _, err := j.claim(worker, time.Second); !errors.Is(err, errJournalLease) {
		t.Fatal("terminal operation re-executed", err)
	}
	replay, isReplay, err := j.admit(ctx, "lease-recovery", sandboxOperation("acme"))
	if err != nil || !isReplay || replay.OperationID != r.OperationID || replay.State != "Succeeded" {
		t.Fatal("terminal replay lost original result", replay, err)
	}
}
func TestOperationJournalPostgresConcurrentClaimsAndAppendOnlyEvents(t *testing.T) {
	j, owner, _ := operationPostgresFixture(t)
	if _, _, err := j.admit(journalContext("acme", "human", false), "claim-race", sandboxOperation("acme")); err != nil {
		t.Fatal(err)
	}
	start := make(chan struct{})
	errs := make(chan error, 16)
	for i := 0; i < 16; i++ {
		go func(n int) {
			<-start
			_, err := j.claim(journalContext("acme", fmt.Sprintf("worker-%d", n), true), 30*time.Second)
			errs <- err
		}(i)
	}
	close(start)
	good := 0
	for i := 0; i < 16; i++ {
		err := <-errs
		if err == nil {
			good++
		} else if !errors.Is(err, errJournalLease) {
			t.Fatal(err)
		}
	}
	if good != 1 {
		t.Fatal("lease race had multiple winners", good)
	}
	for _, db := range []*sql.DB{j.db, owner} {
		for _, verb := range []string{"UPDATE tenant_runtime.operation_events SET code='NONE' WHERE tenant_ref='acme'", "DELETE FROM tenant_runtime.operation_events WHERE tenant_ref='acme'"} {
			if _, err := db.Exec(verb); err == nil {
				t.Fatal("event history changed", verb)
			}
		}
	}
	for _, query := range []string{`UPDATE tenant_runtime.operation_intents SET command_json=jsonb_set(command_json,'{action}','"service_instance_delete"') WHERE tenant_ref='acme'`, `UPDATE tenant_runtime.operations SET request_hash='rewritten' WHERE tenant_ref='acme'`} {
		if _, err := owner.Exec(query); err == nil {
			t.Fatal("immutable admission changed")
		}
	}
	events, err := j.events(journalContext("acme", "human", false), "missing", 0, 100)
	if !errors.Is(err, errJournalNotFound) || events != nil {
		t.Fatal("missing operation history exposed", err)
	}
	var operationID string
	if err := owner.QueryRow(`SELECT operation_id FROM tenant_runtime.operations WHERE tenant_ref='acme'`).Scan(&operationID); err != nil {
		t.Fatal(err)
	}
	events, err = j.events(journalContext("acme", "human", false), operationID, 0, 1)
	if err != nil || len(events) != 1 || events[0].ActorSubject != "human" || events[0].ActorKind != "human" {
		t.Fatal("admission attribution missing", events, err)
	}
	events, err = j.events(journalContext("acme", "human", false), operationID, events[0].Sequence, 100)
	if err != nil || len(events) != 1 || events[0].ActorKind != "service" || !strings.HasPrefix(events[0].ActorSubject, "worker-") {
		t.Fatal("worker attribution or event cursor missing", events, err)
	}
	if _, err := j.events(journalContext("other", "human", false), operationID, 0, 100); !errors.Is(err, errJournalNotFound) {
		t.Fatal("cross-tenant event history exposed", err)
	}
	if journalCount(t, owner, "operation_events", "acme") != 2 {
		t.Fatal("failed mutation changed events")
	}
}

func TestOperationJournalPostgresExpiryDuringOutcome(t *testing.T) {
	j, owner, _ := operationPostgresFixture(t)
	human := journalContext("acme", "human", false)
	worker := journalContext("acme", "worker", true)
	r, _, err := j.admit(human, "expiry-during-tx", sandboxOperation("acme"))
	if err != nil {
		t.Fatal(err)
	}
	l, err := j.claim(worker, time.Second)
	if err != nil {
		t.Fatal(err)
	}
	_, err = owner.Exec(`CREATE FUNCTION tenant_runtime.delay_fixture_outcome() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN IF NEW.journal_state='Succeeded' THEN PERFORM pg_sleep(1.05); END IF; RETURN NEW; END $$;
 CREATE TRIGGER fixture_outcome BEFORE UPDATE ON tenant_runtime.operations FOR EACH ROW EXECUTE FUNCTION tenant_runtime.delay_fixture_outcome()`)
	if err != nil {
		t.Fatal(err)
	}
	if err := j.outcome(worker, l, "Succeeded", "OBSERVATION_CONFIRMED"); !errors.Is(err, errJournalLease) {
		t.Fatal("lease checked only before transaction pause", err)
	}
	actual, err := j.get(human, r.OperationID)
	if err != nil || actual.State != "Running" {
		t.Fatal("expired transaction published outcome", actual, err)
	}
	if journalCount(t, owner, "operation_events", "acme") != 2 {
		t.Fatal("expired transaction appended a stage")
	}
	recovered, err := j.claim(worker, 30*time.Second)
	if err != nil || recovered.Mode != "Reconcile" {
		t.Fatal("expired paused transaction not recoverable", recovered, err)
	}
}

func TestOperationJournalPostgresLegacyGrantReplayCannotEraseHistory(t *testing.T) {
	j, owner, _ := operationPostgresFixture(t)
	ctx := journalContext("acme", "human", false)
	if _, _, err := j.admit(ctx, "retained-command", sandboxOperation("acme")); err != nil {
		t.Fatal(err)
	}
	bootstrap, err := os.ReadFile(filepath.Join("..", "..", "..", "operations", "supabase-billing", "tenant-runtime-state.sql"))
	if err != nil {
		t.Fatal(err)
	}
	// This is the actual legacy SQL, not a model of its grants. Direct replay
	// succeeds and regrants DELETE; do not rely on an unrelated API verifier.
	if _, err := owner.Exec(string(bootstrap)); err != nil {
		t.Fatal("legacy bootstrap replay did not succeed", err)
	}
	var allowed bool
	if err := owner.QueryRow(`SELECT has_table_privilege('billing_commerce_runtime','tenant_runtime.operation_intents','delete')`).Scan(&allowed); err != nil || !allowed {
		t.Fatal("legacy grant replay not exercised", allowed, err)
	}
	for _, query := range []string{
		`DELETE FROM tenant_runtime.operation_intents WHERE tenant_ref='acme'`,
		`DELETE FROM tenant_runtime.operation_events WHERE tenant_ref='acme'`,
		`UPDATE tenant_runtime.operation_events SET code='NONE' WHERE tenant_ref='acme'`,
	} {
		if _, err := j.db.Exec(query); err == nil {
			t.Fatal("legacy grants erased or rewrote history", query)
		}
	}
	// Even a broader future privilege grant cannot silently truncate history.
	if _, err := owner.Exec(`GRANT TRUNCATE ON tenant_runtime.operation_intents,tenant_runtime.operation_events TO billing_commerce_runtime`); err != nil {
		t.Fatal(err)
	}
	for _, table := range []string{"operation_intents", "operation_events"} {
		if _, err := j.db.Exec(`TRUNCATE tenant_runtime.` + table); err == nil {
			t.Fatal("history truncated", table)
		}
	}
	migration, err := os.ReadFile(filepath.Join("..", "..", "..", "operations", "supabase-billing", "tenant-operation-journal.sql"))
	if err != nil {
		t.Fatal(err)
	}
	if _, err := owner.Exec(string(migration)); err != nil {
		t.Fatal(err)
	}
	for _, table := range []string{"operation_intents", "operation_events"} {
		for _, privilege := range []string{"delete", "truncate"} {
			if err := owner.QueryRow(`SELECT has_table_privilege('billing_commerce_runtime',$1,$2)`, "tenant_runtime."+table, privilege).Scan(&allowed); err != nil || allowed {
				t.Fatal("migration replay did not restore least privilege", table, privilege, allowed, err)
			}
		}
	}
	if journalCount(t, owner, "operation_intents", "acme") != 1 || journalCount(t, owner, "operation_events", "acme") != 1 {
		t.Fatal("history was lost during grant replay")
	}
}
