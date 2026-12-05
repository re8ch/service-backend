package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/google/uuid"
)

var (
	errJournalIdentity = errors.New("trusted tenant identity context required")
	errJournalConflict = errors.New("idempotency key already bound to another request")
	errJournalLegacy   = errors.New("legacy operation requires explicit reconciliation; no history inferred")
	errJournalLease    = errors.New("operation lease unavailable or lost")
	errJournalNotFound = errors.New("operation not found")
)

// This library exposes no arbitrary operation dispatcher. The sandbox v1
// foundation remains internal; the separately gated v2 conformance adapter is
// the only additional typed entry. A receipt never grants provider authority.
type operationJournal struct{ db *sql.DB }

type operationPrecondition struct {
	UID        string `json:"uid"`
	Generation int64  `json:"generation"`
}

type operationCommand struct {
	Version      int                     `json:"version"`
	Action       string                  `json:"action"`
	ResourceRef  string                  `json:"resourceRef"`
	ServiceClass string                  `json:"serviceClass"`
	Parameters   map[string]any          `json:"parameters"`
	Precondition operationPrecondition   `json:"precondition"`
	Conformance  *conformanceReadCommand `json:"conformance,omitempty"`
}

type operationReceipt struct {
	OperationID    string `json:"operationId"`
	TenantRef      string `json:"tenantRef"`
	ResourceRef    string `json:"resourceRef"`
	Action         string `json:"action"`
	State          string `json:"state"`
	RequestHash    string `json:"requestHash"`
	AcceptedRunUID string `json:"acceptedRunUID,omitempty"`
	AcceptedRunRef string `json:"acceptedRunRef,omitempty"`
}

type operationLease struct {
	Receipt   operationReceipt
	Command   operationCommand
	Token     string
	Owner     string
	Attempt   int64
	Mode      string // Execute or Reconcile. Reconcile must never resend the original write.
	ExpiresAt time.Time
}

func journalIdentity(ctx context.Context, worker bool) (identity, error) {
	id, ok := ctx.Value(identityKey{}).(identity)
	if !ok || id.Subject == "" || len(id.Subject) > 200 || !organizationRef.MatchString(id.Tenant) ||
		(!id.Service && id.OrganizationRef != id.Tenant) || (worker && !id.Service) {
		return identity{}, errJournalIdentity
	}
	return id, nil
}

func normalizeOperationCommand(tenant string, in operationCommand) (operationCommand, []byte, string, error) {
	if in.Version == 2 {
		return normalizeConformanceCommand(tenant, in)
	}
	if in.Conformance != nil {
		return in, nil, "", errors.New("v1 command cannot contain a conformance profile")
	}
	if in.Version != 1 || in.ServiceClass != "sandbox.runtime.v1" || len(in.Parameters) != 0 || in.Precondition.Generation < 1 {
		return in, nil, "", errors.New("unsupported operation command: v1 only accepts parameter-free sandbox lifecycle actions")
	}
	switch in.Action {
	case "service_instance_suspend", "service_instance_resume", "service_instance_delete":
	default:
		return in, nil, "", errors.New("unsupported operation action")
	}
	name, err := resourceName(tenant, in.ResourceRef)
	if err != nil || len(name) > 63 || strings.ContainsRune(name, '.') || !kubernetesName.MatchString(name) {
		return in, nil, "", errors.New("operation resource must be a same-tenant service")
	}
	uid, err := uuid.Parse(in.Precondition.UID)
	if err != nil {
		return in, nil, "", errors.New("operation requires an exact resource UID")
	}
	in.Precondition.UID = uid.String()
	in.Parameters = map[string]any{}
	raw, err := canonicalJSON(in)
	if err != nil {
		return in, nil, "", err
	}
	hash, err := canonicalHash(in)
	return in, raw, hash, err
}

// Admit commits the immutable command, initial receipt and initial event
// atomically. PostgreSQL's tenant/key unique constraint arbitrates concurrent
// replicas; the subsequent statement sees the winning committed row.
func (j operationJournal) admit(ctx context.Context, key string, command operationCommand) (operationReceipt, bool, error) {
	return j.admitObserved(ctx, key, command, "")
}
func (j operationJournal) admitObserved(ctx context.Context, key string, command operationCommand, resourceVersion string) (operationReceipt, bool, error) {
	var empty operationReceipt
	id, err := journalIdentity(ctx, false)
	if err != nil {
		return empty, false, err
	}
	if command.Version == 2 && !conformanceRV.MatchString(resourceVersion) {
		return empty, false, errors.New("fresh admission resourceVersion required")
	}
	if command.Version != 2 && resourceVersion != "" {
		return empty, false, errors.New("unsupported admission observation")
	}
	if command.Version == 2 {
		if _, err = conformanceAdmin(ctx); err != nil {
			return empty, false, err
		}
	}
	if !utf8.ValidString(key) || utf8.RuneCountInString(key) < 8 || utf8.RuneCountInString(key) > 128 || strings.ContainsRune(key, 0) {
		return empty, false, errors.New("invalid operation idempotency key")
	}
	command, raw, hash, err := normalizeOperationCommand(id.Tenant, command)
	if err != nil {
		return empty, false, err
	}
	receipt := operationReceipt{OperationID: "op_" + uuid.NewString(), TenantRef: id.Tenant, ResourceRef: command.ResourceRef, Action: command.Action, State: "Accepted", RequestHash: hash}
	result, _ := json.Marshal(receipt)
	tx, err := j.db.BeginTx(ctx, nil)
	if err != nil {
		return empty, false, err
	}
	defer tx.Rollback()
	kind := "human"
	if id.Service {
		kind = "service"
	}
	query := `INSERT INTO tenant_runtime.operations
  (operation_id,tenant_ref,resource_ref,action,idempotency_key,request_hash,result_json,created_at,journal_version,actor_subject,actor_kind,journal_state,admitted_at,updated_at)
  VALUES($1,$2,$3,$4,$5,$6,$7,clock_timestamp()::text,1,$8,$9,'Accepted',clock_timestamp(),clock_timestamp())
  ON CONFLICT(tenant_ref,idempotency_key) DO NOTHING`
	args := []any{receipt.OperationID, id.Tenant, command.ResourceRef, command.Action, key, hash, string(result), id.Subject, kind}
	if command.Version == 2 {
		query = strings.Replace(query, "admitted_at,updated_at)", "admitted_at,updated_at,admission_resource_version)", 1)
		query = strings.Replace(query, "clock_timestamp(),clock_timestamp())", "clock_timestamp(),clock_timestamp(),$10)", 1)
		args = append(args, resourceVersion)
	}
	inserted, err := tx.ExecContext(ctx, query, args...)
	if err != nil {
		return empty, false, err
	}
	n, err := inserted.RowsAffected()
	if err != nil {
		return empty, false, err
	}
	if n == 0 {
		var version sql.NullInt64
		var storedHash, storedResult string
		err = tx.QueryRowContext(ctx, `SELECT journal_version,request_hash,result_json FROM tenant_runtime.operations WHERE tenant_ref=$1 AND idempotency_key=$2`, id.Tenant, key).Scan(&version, &storedHash, &storedResult)
		if err != nil {
			return empty, false, err
		}
		if !version.Valid {
			return empty, false, errJournalLegacy
		}
		if version.Int64 != 1 || storedHash != hash {
			return empty, false, errJournalConflict
		}
		if err = json.Unmarshal([]byte(storedResult), &receipt); err != nil {
			return empty, false, err
		}
		if err = tx.Commit(); err != nil {
			return empty, false, err
		}
		return receipt, true, nil
	}
	if _, err = tx.ExecContext(ctx, `INSERT INTO tenant_runtime.operation_intents(operation_id,tenant_ref,command_json) VALUES($1,$2,$3::jsonb)`, receipt.OperationID, id.Tenant, string(raw)); err != nil {
		return empty, false, err
	}
	if err = journalEvent(ctx, tx, receipt, "Accepted", "NONE", 0); err != nil {
		return empty, false, err
	}
	if err = tx.Commit(); err != nil {
		return empty, false, err
	}
	return receipt, false, nil
}

func journalEvent(ctx context.Context, tx *sql.Tx, r operationReceipt, event, code string, attempt int64) error {
	id, err := journalIdentity(ctx, false)
	if err != nil {
		return err
	}
	kind := "human"
	if id.Service {
		kind = "service"
	}
	_, err = tx.ExecContext(ctx, `INSERT INTO tenant_runtime.operation_events(tenant_ref,operation_id,event_type,state,code,attempt,actor_subject,actor_kind) VALUES($1,$2,$3,$4,$5,$6,$7,$8)`, r.TenantRef, r.OperationID, event, r.State, code, attempt, id.Subject, kind)
	return err
}

func journalLeaseDuration(ttl time.Duration) (int64, error) {
	if ttl < time.Second || ttl > 5*time.Minute || ttl%time.Second != 0 {
		return 0, errors.New("lease duration must be whole seconds from 1 through 300")
	}
	return int64(ttl / time.Second), nil
}

// Claim uses the existing PostgreSQL row-lock primitive, not a new controller.
// An expired Running lease means the effect may have happened. Its successor
// receives Reconcile, never another authorization to send the original write.
func (j operationJournal) claim(ctx context.Context, ttl time.Duration) (operationLease, error) {
	return j.claimMatching(ctx, ttl, "", false)
}
func (j operationJournal) claimMatching(ctx context.Context, ttl time.Duration, operationID string, platform bool) (operationLease, error) {
	var l operationLease
	id, err := journalIdentity(ctx, true)
	version := "1"
	if platform {
		id, err = conformanceAdmin(ctx)
		version = "2"
	}
	if err != nil {
		return l, err
	}
	seconds, err := journalLeaseDuration(ttl)
	if err != nil {
		return l, err
	}
	tx, err := j.db.BeginTx(ctx, nil)
	if err != nil {
		return l, err
	}
	defer tx.Rollback()
	var state, raw string
	err = tx.QueryRowContext(ctx, `SELECT o.operation_id,o.resource_ref,o.action,o.request_hash,o.journal_state,i.command_json::text,i.attempts
  FROM tenant_runtime.operation_intents i JOIN tenant_runtime.operations o USING(tenant_ref,operation_id)
  WHERE i.tenant_ref=$1 AND i.completed_at IS NULL AND i.available_at<=clock_timestamp()
   AND (i.lease_expires_at IS NULL OR i.lease_expires_at<=clock_timestamp())
   AND o.journal_version=1 AND i.command_json->>'version'=$2 AND ($3='' OR i.operation_id=$3) AND o.journal_state IN ('Accepted','Running','ReconciliationRequired')
  ORDER BY i.available_at,i.operation_id FOR UPDATE OF i SKIP LOCKED LIMIT 1`, id.Tenant, version, operationID).Scan(&l.Receipt.OperationID, &l.Receipt.ResourceRef, &l.Receipt.Action, &l.Receipt.RequestHash, &state, &raw, &l.Attempt)
	if errors.Is(err, sql.ErrNoRows) {
		return l, errJournalLease
	}
	if err != nil {
		return l, err
	}
	if err = json.Unmarshal([]byte(raw), &l.Command); err != nil {
		return l, err
	}
	_, _, hash, err := normalizeOperationCommand(id.Tenant, l.Command)
	if err != nil || hash != l.Receipt.RequestHash {
		return l, errors.New("stored operation command integrity mismatch")
	}
	l.Receipt.TenantRef = id.Tenant
	l.Mode = "Execute"
	l.Receipt.State = "Running"
	if state != "Accepted" {
		l.Mode = "Reconcile"
		l.Receipt.State = "ReconciliationRequired"
	}
	l.Attempt++
	l.Token = uuid.NewString()
	l.Owner = id.Subject
	err = tx.QueryRowContext(ctx, `UPDATE tenant_runtime.operation_intents SET lease_token=$1,lease_owner=$2,lease_expires_at=clock_timestamp()+$3*interval '1 second',attempts=$4 WHERE tenant_ref=$5 AND operation_id=$6 RETURNING lease_expires_at`, l.Token, l.Owner, seconds, l.Attempt, id.Tenant, l.Receipt.OperationID).Scan(&l.ExpiresAt)
	if err != nil {
		return l, err
	}
	if err = journalState(ctx, tx, l.Receipt); err != nil {
		return l, err
	}
	code := "NONE"
	if state == "Running" {
		code = "EXECUTOR_INTERRUPTED"
	}
	if state == "ReconciliationRequired" {
		code = "EFFECT_UNKNOWN"
	}
	if err = journalEvent(ctx, tx, l.Receipt, "Claimed", code, l.Attempt); err != nil {
		return l, err
	}
	if err = tx.Commit(); err != nil {
		return l, err
	}
	return l, nil
}

func journalState(ctx context.Context, tx *sql.Tx, r operationReceipt) error {
	result, _ := json.Marshal(r)
	_, err := tx.ExecContext(ctx, `UPDATE tenant_runtime.operations SET journal_state=$1,updated_at=clock_timestamp(),result_json=$2 WHERE tenant_ref=$3 AND operation_id=$4 AND journal_version=1`, r.State, string(result), r.TenantRef, r.OperationID)
	return err
}

// A lease token is only usable by its authenticated service subject and tenant.
// The database clock and row lock fence even a worker that resumes after expiry.
func lockJournalLease(ctx context.Context, tx *sql.Tx, id identity, l operationLease) (operationReceipt, error) {
	r := operationReceipt{TenantRef: id.Tenant, OperationID: l.Receipt.OperationID}
	var expires time.Time
	var live bool
	var token, owner, state string
	var attempt int64
	err := tx.QueryRowContext(ctx, `SELECT lease_token::text,lease_owner,lease_expires_at,lease_expires_at>clock_timestamp(),attempts FROM tenant_runtime.operation_intents WHERE tenant_ref=$1 AND operation_id=$2 AND completed_at IS NULL AND lease_token IS NOT NULL FOR UPDATE`, id.Tenant, r.OperationID).Scan(&token, &owner, &expires, &live, &attempt)
	if errors.Is(err, sql.ErrNoRows) {
		return r, errJournalLease
	}
	if err != nil {
		return r, err
	}
	if !live || token != l.Token || owner != id.Subject || l.Owner != id.Subject || l.Receipt.TenantRef != id.Tenant || l.Attempt != attempt {
		return r, errJournalLease
	}
	err = tx.QueryRowContext(ctx, `SELECT resource_ref,action,request_hash,journal_state FROM tenant_runtime.operations WHERE tenant_ref=$1 AND operation_id=$2 AND journal_version=1`, id.Tenant, r.OperationID).Scan(&r.ResourceRef, &r.Action, &r.RequestHash, &state)
	if err != nil {
		return r, err
	}
	if !id.Service && (r.Action != conformanceReadAction || r.ResourceRef != conformanceReadResource) {
		return r, errJournalIdentity
	}
	r.State = state
	return r, nil
}

func (j operationJournal) renew(ctx context.Context, l operationLease, ttl time.Duration) (time.Time, error) {
	var expires time.Time
	id, err := journalLeaseActor(ctx, l)
	if err != nil {
		return expires, err
	}
	seconds, err := journalLeaseDuration(ttl)
	if err != nil {
		return expires, err
	}
	tx, err := j.db.BeginTx(ctx, nil)
	if err != nil {
		return expires, err
	}
	defer tx.Rollback()
	r, err := lockJournalLease(ctx, tx, id, l)
	if err != nil {
		return expires, err
	}
	err = tx.QueryRowContext(ctx, `UPDATE tenant_runtime.operation_intents SET lease_expires_at=clock_timestamp()+$1*interval '1 second' WHERE tenant_ref=$2 AND operation_id=$3 AND lease_token=$4 AND lease_owner=$5 AND lease_expires_at>clock_timestamp() RETURNING lease_expires_at`, seconds, id.Tenant, r.OperationID, l.Token, id.Subject).Scan(&expires)
	if errors.Is(err, sql.ErrNoRows) {
		return expires, errJournalLease
	}
	if err != nil {
		return expires, err
	}
	if err = journalEvent(ctx, tx, r, "LeaseRenewed", "NONE", l.Attempt); err != nil {
		return expires, err
	}
	if err = tx.Commit(); err != nil {
		return expires, err
	}
	return expires, nil
}

// Stage and outcome accept bounded codes, never arbitrary provider results,
// error messages, credentials or logs. Reconciliation leases cannot dispatch.
func (j operationJournal) stage(ctx context.Context, l operationLease, code string) error {
	if code != "DISPATCHING" && code != "OBSERVING" {
		return errors.New("unsupported operation stage")
	}
	return j.record(ctx, l, "Stage", code, "")
}
func (j operationJournal) outcome(ctx context.Context, l operationLease, state, code string) error {
	valid := state == "Succeeded" && code == "OBSERVATION_CONFIRMED" || state == "Failed" && (code == "PROVIDER_REJECTED" || code == "PRECONDITION_FAILED") || state == "ReconciliationRequired" && code == "EFFECT_UNKNOWN"
	if !valid {
		return errors.New("unsupported operation outcome")
	}
	return j.record(ctx, l, "Outcome", code, state)
}
func (j operationJournal) record(ctx context.Context, l operationLease, event, code, next string) error {
	return j.recordBound(ctx, l, event, code, next, nil)
}
func (j operationJournal) recordBound(ctx context.Context, l operationLease, event, code, next string, binding *conformanceRunBinding) error {
	id, err := journalLeaseActor(ctx, l)
	if err != nil {
		return err
	}
	tx, err := j.db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	r, err := lockJournalLease(ctx, tx, id, l)
	if err != nil {
		return err
	}
	if r.Action == conformanceReadAction && next == "Succeeded" {
		if binding == nil || l.Command.Version != 2 || r.RequestHash != l.Receipt.RequestHash {
			return errors.New("server-owned conformance provider readback required")
		}
		expectedRef, _ := conformanceRunName(r.OperationID)
		if binding.RunRef != "apiconformance://api-conformance-system/"+expectedRef {
			return errors.New("provider Run reference differs")
		}
		if _, err := uuid.Parse(binding.RunUID); err != nil {
			return errors.New("provider Run UID required")
		}
		r.AcceptedRunUID = binding.RunUID
		r.AcceptedRunRef = binding.RunRef
	} else if binding != nil {
		return errors.New("unsupported provider receipt")
	}
	if code == "DISPATCHING" && r.State != "Running" {
		return errors.New("reconciliation lease cannot dispatch original command")
	}
	if next != "" {
		r.State = next
		if err = journalState(ctx, tx, r); err != nil {
			return err
		}
	}
	// Recheck the database clock at the write, not only when the row was
	// locked: a process can pause while holding a transaction open.
	kind := "human"
	if id.Service {
		kind = "service"
	}
	inserted, err := tx.ExecContext(ctx, `INSERT INTO tenant_runtime.operation_events(tenant_ref,operation_id,event_type,state,code,attempt,actor_subject,actor_kind)
 SELECT tenant_ref,operation_id,$3,$4,$5,attempts,$7,$8 FROM tenant_runtime.operation_intents
 WHERE tenant_ref=$1 AND operation_id=$2 AND lease_token=$6 AND lease_owner=$7 AND lease_expires_at>clock_timestamp()`, id.Tenant, r.OperationID, event, r.State, code, l.Token, id.Subject, kind)
	if err != nil {
		return err
	}
	if n, _ := inserted.RowsAffected(); n != 1 {
		return errJournalLease
	}
	if next != "" {
		query := `UPDATE tenant_runtime.operation_intents SET completed_at=clock_timestamp(),lease_token=NULL,lease_owner=NULL,lease_expires_at=NULL`
		if next == "ReconciliationRequired" {
			query = `UPDATE tenant_runtime.operation_intents SET lease_token=NULL,lease_owner=NULL,lease_expires_at=NULL,available_at=clock_timestamp()`
		}
		updated, err := tx.ExecContext(ctx, query+` WHERE tenant_ref=$1 AND operation_id=$2 AND lease_token=$3 AND lease_owner=$4 AND lease_expires_at>clock_timestamp()`, id.Tenant, r.OperationID, l.Token, id.Subject)
		if err != nil {
			return err
		}
		if n, _ := updated.RowsAffected(); n != 1 {
			return errJournalLease
		}
	}
	return tx.Commit()
}

func (j operationJournal) get(ctx context.Context, operationID string) (operationReceipt, error) {
	var r operationReceipt
	id, err := journalIdentity(ctx, false)
	if err != nil {
		return r, err
	}
	var raw string
	var version sql.NullInt64
	err = j.db.QueryRowContext(ctx, `SELECT journal_version,result_json FROM tenant_runtime.operations WHERE tenant_ref=$1 AND operation_id=$2`, id.Tenant, operationID).Scan(&version, &raw)
	if errors.Is(err, sql.ErrNoRows) {
		return r, errJournalNotFound
	}
	if err != nil {
		return r, err
	}
	if !version.Valid {
		return r, errJournalLegacy
	}
	if version.Int64 != 1 {
		return r, errors.New("unsupported operation journal version")
	}
	err = json.Unmarshal([]byte(raw), &r)
	return r, err
}

// Events is an internal, tenant-scoped cursor view. No public endpoint is added.
type operationEvent struct {
	Sequence     int64
	Type         string
	State        string
	Code         string
	Attempt      int64
	ActorSubject string
	ActorKind    string
	CreatedAt    time.Time
}

func (j operationJournal) events(ctx context.Context, operationID string, after int64, limit int) ([]operationEvent, error) {
	id, err := journalIdentity(ctx, false)
	if err != nil {
		return nil, err
	}
	if after < 0 || limit < 1 || limit > 100 {
		return nil, errors.New("invalid operation event cursor")
	}
	if _, err := j.get(ctx, operationID); err != nil {
		return nil, err
	}
	rows, err := j.db.QueryContext(ctx, `SELECT sequence,event_type,state,code,attempt,actor_subject,actor_kind,created_at FROM tenant_runtime.operation_events WHERE tenant_ref=$1 AND operation_id=$2 AND sequence>$3 ORDER BY sequence LIMIT $4`, id.Tenant, operationID, after, limit)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	result := []operationEvent{}
	for rows.Next() {
		var e operationEvent
		if err := rows.Scan(&e.Sequence, &e.Type, &e.State, &e.Code, &e.Attempt, &e.ActorSubject, &e.ActorKind, &e.CreatedAt); err != nil {
			return nil, err
		}
		result = append(result, e)
	}
	return result, rows.Err()
}
