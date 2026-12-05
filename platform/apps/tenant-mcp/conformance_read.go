package main

// The platform organization is an actual verified organization, not a tenant
// supplied by a request or synthesized from a platform administrator boolean.
import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strings"
	"time"

	"github.com/google/uuid"
)

const conformanceReadAction = "conformance_read_request"
const conformanceReadClass = "platform.api-conformance.read.v1"
const conformanceReadResource = "conformance://admin/re8ch/identity-public-denial-contract"
const conformanceReadTarget = "identity-public-denial-contract"
const conformanceReadCommit = "7036d6c546ee28281ed956dd9c649f3972e7ea1c"
const conformanceReadImage = "sha256:459e5c72a9163514ad85c226cd84f61614a155712b1c5c94bf3ed8a1a97f8138"
const conformanceReadSchema = "1b56678cc792a5df52cab791bca88670b1fb5b9e13ea2bd4fbfc866680982878"
const conformanceReadProfile = "identity-public-denial-read/v1"

var conformanceHash = regexp.MustCompile(`^sha256:[0-9a-f]{64}$`)
var conformanceRV = regexp.MustCompile(`^[1-9][0-9]{0,29}$`)

type conformancePublication struct {
	Repository     string `json:"repository"`
	Commit         string `json:"commit"`
	Branch         string `json:"branch"`
	ImageDigest    string `json:"imageDigest"`
	SchemaSHA256   string `json:"schemaSha256"`
	InstallationID string `json:"installationId"`
}
type conformanceReadCommand struct {
	ScopeKind        string                 `json:"scopeKind"`
	ClusterRef       string                 `json:"clusterRef"`
	TargetRef        string                 `json:"targetRef"`
	TargetSpecSHA256 string                 `json:"targetSpecSha256"`
	Publication      conformancePublication `json:"publication"`
}

func expectedConformancePublication() conformancePublication {
	return conformancePublication{"re8ch/cloud-functions", conformanceReadCommit, "master", conformanceReadImage, conformanceReadSchema, "171153917"}
}
func conformanceAdmin(ctx context.Context) (identity, error) {
	id, err := journalIdentity(ctx, false)
	if err != nil || id.Service || id.Tenant != "admin" || id.OrganizationRef != "admin" || id.Role != "admin" || !id.PlatformAdmin {
		return identity{}, errors.New("verified active platform Admin organization membership required")
	}
	return id, nil
}
func normalizeConformanceCommand(tenant string, in operationCommand) (operationCommand, []byte, string, error) {
	c := in.Conformance
	if tenant != "admin" || in.Version != 2 || in.Action != conformanceReadAction || in.ResourceRef != conformanceReadResource ||
		in.ServiceClass != conformanceReadClass || len(in.Parameters) != 0 || in.Precondition.Generation < 1 || c == nil ||
		c.ScopeKind != "platform" || c.ClusterRef != "re8ch" || c.TargetRef != conformanceReadTarget ||
		!conformanceHash.MatchString(c.TargetSpecSHA256) || c.Publication != expectedConformancePublication() {
		return in, nil, "", errors.New("unsupported fixed platform conformance read command")
	}
	u, err := uuid.Parse(in.Precondition.UID)
	if err != nil {
		return in, nil, "", errors.New("exact conformance target UID required")
	}
	in.Precondition.UID = u.String()
	in.Parameters = map[string]any{}
	raw, err := canonicalJSON(in)
	if err != nil {
		return in, nil, "", err
	}
	hash, err := canonicalHash(in)
	return in, raw, hash, err
}
func conformanceRunName(operationID string) (string, error) {
	u, err := uuid.Parse(strings.TrimPrefix(operationID, "op_"))
	if err != nil || operationID != "op_"+u.String() {
		return "", errors.New("invalid conformance operation ID")
	}
	return "identity-read-" + strings.ReplaceAll(u.String(), "-", ""), nil
}
func conformanceRun(command operationCommand, operationID, hash string) (map[string]any, error) {
	_, _, normalized, err := normalizeConformanceCommand("admin", command)
	if err != nil || normalized != hash {
		return nil, errors.New("invalid stored conformance intent")
	}
	name, err := conformanceRunName(operationID)
	if err != nil {
		return nil, err
	}
	return map[string]any{"apiVersion": "conformance.re8ch.com/v1alpha1", "kind": "APIConformanceRun",
		"metadata": map[string]any{"name": name, "namespace": "api-conformance-system", "labels": map[string]any{"conformance.re8ch.com/target": conformanceReadTarget},
			"annotations": map[string]any{"conformance.re8ch.com/request-profile": conformanceReadProfile, "conformance.re8ch.com/operation-id": operationID,
				"conformance.re8ch.com/request-hash": hash, "conformance.re8ch.com/target-uid": command.Precondition.UID,
				"conformance.re8ch.com/target-spec-sha256": command.Conformance.TargetSpecSHA256, "conformance.re8ch.com/target-generation": fmt.Sprint(command.Precondition.Generation)}},
		"spec": map[string]any{"operationBinding": map[string]any{"profile": conformanceReadProfile, "operationId": operationID, "requestHash": hash, "targetUID": command.Precondition.UID, "targetGeneration": command.Precondition.Generation, "targetSpecSha256": command.Conformance.TargetSpecSHA256}, "targetRef": conformanceReadTarget, "mode": "read", "trigger": "manual", "commit": conformanceReadCommit,
			"imageDigest": conformanceReadImage, "publication": map[string]any{"repository": command.Conformance.Publication.Repository, "commit": command.Conformance.Publication.Commit, "branch": command.Conformance.Publication.Branch, "imageDigest": command.Conformance.Publication.ImageDigest, "schemaSha256": command.Conformance.Publication.SchemaSHA256, "installationId": command.Conformance.Publication.InstallationID}}}, nil
}

// A platform human may execute only this fixed command. The old service-only
// sandbox worker remains separate and cannot pick up a v2 platform request.
func journalLeaseActor(ctx context.Context, l operationLease) (identity, error) {
	if l.Command.Version == 2 {
		return conformanceAdmin(ctx)
	}
	return journalIdentity(ctx, true)
}
func (j operationJournal) claimConformanceRead(ctx context.Context, operationID string, ttl time.Duration) (operationLease, error) {
	if _, err := conformanceRunName(operationID); err != nil {
		return operationLease{}, err
	}
	return j.claimMatching(ctx, ttl, operationID, true)
}

// Provider receipts are data from a fixed server-side GET, never HTTP request
// results. Confirming a Run means accepted execution intent, not passing tests.
func confirmConformanceRun(command operationCommand, operationID, hash string, value map[string]any) (string, error) {
	expected, err := conformanceRun(command, operationID, hash)
	if err != nil {
		return "", err
	}
	m := object(value["metadata"])
	em := object(expected["metadata"])
	uid, err := uuid.Parse(asString(m, "uid"))
	if err != nil {
		return "", errors.New("provider Run UID required")
	}
	actualSpec, err := canonicalJSON(value["spec"])
	if err != nil {
		return "", err
	}
	wantedSpec, err := canonicalJSON(expected["spec"])
	if err != nil {
		return "", err
	}
	if asString(value, "apiVersion") != expected["apiVersion"] || asString(value, "kind") != expected["kind"] ||
		asString(m, "name") != em["name"] || asString(m, "namespace") != em["namespace"] || string(actualSpec) != string(wantedSpec) {
		return "", errors.New("provider Run differs from durable immutable intent")
	}
	for k, v := range object(em["annotations"]) {
		if object(m["annotations"])[k] != v {
			return "", fmt.Errorf("provider Run association differs")
		}
	}
	for k, v := range object(em["labels"]) {
		if object(m["labels"])[k] != v {
			return "", errors.New("provider Run target differs")
		}
	}
	return uid.String(), nil
}

func decodeConformanceCommand(raw string) (operationCommand, error) {
	var command operationCommand
	d := json.NewDecoder(strings.NewReader(raw))
	d.DisallowUnknownFields()
	err := d.Decode(&command)
	return command, err
}

// The runtime cannot submit a receipt. It can only fetch this server-held
// command and consume its one dispatch stage while the initiating actor's lease
// is live. An ambiguous consumed dispatch is never reauthorized for creation.
func (j operationJournal) conformanceRuntimeGrant(ctx context.Context, operationID string, consume bool) (map[string]any, error) {
	id, err := conformanceAdmin(ctx)
	if err != nil {
		return nil, err
	}
	tx, err := j.db.BeginTx(ctx, nil)
	if err != nil {
		return nil, err
	}
	defer tx.Rollback()
	var l operationLease
	var raw, state string
	err = tx.QueryRowContext(ctx, `SELECT o.resource_ref,o.action,o.request_hash,o.journal_state,i.command_json::text,
 i.lease_token::text,i.lease_owner,i.attempts,i.lease_expires_at
 FROM tenant_runtime.operation_intents i JOIN tenant_runtime.operations o USING(tenant_ref,operation_id)
 WHERE i.tenant_ref=$1 AND i.operation_id=$2 AND i.completed_at IS NULL AND i.command_json->>'version'='2'
 AND i.lease_owner=$3 AND i.lease_token IS NOT NULL FOR UPDATE OF i`, id.Tenant, operationID, id.Subject).
		Scan(&l.Receipt.ResourceRef, &l.Receipt.Action, &l.Receipt.RequestHash, &state, &raw, &l.Token, &l.Owner, &l.Attempt, &l.ExpiresAt)
	if err != nil {
		return nil, errJournalLease
	}
	l.Command, err = decodeConformanceCommand(raw)
	if err != nil {
		return nil, err
	}
	l.Receipt.OperationID = operationID
	l.Receipt.TenantRef = id.Tenant
	l.Receipt.State = state
	if _, err = lockJournalLease(ctx, tx, id, l); err != nil {
		return nil, err
	}
	if state != "Running" && state != "ReconciliationRequired" {
		return nil, errJournalLease
	}
	run, err := conformanceRun(l.Command, operationID, l.Receipt.RequestHash)
	if err != nil {
		return nil, err
	}
	mode := "Reconcile"
	if consume && state == "Running" {
		var prepared, claimed bool
		err = tx.QueryRowContext(ctx, `SELECT
   EXISTS(SELECT 1 FROM tenant_runtime.operation_events WHERE tenant_ref=$1 AND operation_id=$2 AND attempt=$3 AND code='DISPATCHING'),
   EXISTS(SELECT 1 FROM tenant_runtime.operation_events WHERE tenant_ref=$1 AND operation_id=$2 AND attempt=$3 AND code='DISPATCH_CLAIMED')`, id.Tenant, operationID, l.Attempt).Scan(&prepared, &claimed)
		if err != nil {
			return nil, err
		}
		if !prepared {
			return nil, errors.New("dispatch was not prepared by the journal orchestrator")
		}
		if !claimed {
			result, err := tx.ExecContext(ctx, `INSERT INTO tenant_runtime.operation_events(tenant_ref,operation_id,event_type,state,code,attempt,actor_subject,actor_kind)
    SELECT tenant_ref,operation_id,'Stage','Running','DISPATCH_CLAIMED',attempts,$3,'human' FROM tenant_runtime.operation_intents
    WHERE tenant_ref=$1 AND operation_id=$2 AND lease_owner=$3 AND lease_token=$4 AND lease_expires_at>clock_timestamp()`, id.Tenant, operationID, id.Subject, l.Token)
			if err != nil {
				return nil, err
			}
			if n, _ := result.RowsAffected(); n != 1 {
				return nil, errJournalLease
			}
			mode = "Execute"
		}
	}
	if err = tx.Commit(); err != nil {
		return nil, err
	}
	return map[string]any{"operationId": operationID, "requestHash": l.Receipt.RequestHash, "command": l.Command, "mode": mode, "run": run, "attempt": l.Attempt}, nil
}

type conformanceRunBinding struct{ RunUID, RunRef string }

func (j operationJournal) confirmConformanceAccepted(ctx context.Context, l operationLease, value map[string]any) (operationReceipt, error) {
	uid, err := confirmConformanceRun(l.Command, l.Receipt.OperationID, l.Receipt.RequestHash, value)
	if err != nil {
		return operationReceipt{}, err
	}
	name, err := conformanceRunName(l.Receipt.OperationID)
	if err != nil {
		return operationReceipt{}, err
	}
	binding := conformanceRunBinding{uid, "apiconformance://api-conformance-system/" + name}
	if err = j.recordBound(ctx, l, "Outcome", "OBSERVATION_CONFIRMED", "Succeeded", &binding); err != nil {
		return operationReceipt{}, err
	}
	r := l.Receipt
	r.State = "Succeeded"
	r.AcceptedRunUID = uid
	r.AcceptedRunRef = binding.RunRef
	return r, nil
}

// The public input is only a key for this fixed request. That key binds the
// first admitted material snapshot, even after a later target/status change.
// Replays never replace the command with a fresh server observation.
func (j operationJournal) existingConformanceRead(ctx context.Context, key string) (operationReceipt, operationCommand, bool, error) {
	var r operationReceipt
	var command operationCommand
	id, err := conformanceAdmin(ctx)
	if err != nil {
		return r, command, false, err
	}
	var result, raw string
	err = j.db.QueryRowContext(ctx, `SELECT o.result_json,i.command_json::text FROM tenant_runtime.operations o
 JOIN tenant_runtime.operation_intents i USING(tenant_ref,operation_id)
 WHERE o.tenant_ref=$1 AND o.idempotency_key=$2 AND o.action=$3 AND o.resource_ref=$4 AND o.journal_version=1 AND i.command_json->>'version'='2'`, id.Tenant, key, conformanceReadAction, conformanceReadResource).Scan(&result, &raw)
	if errors.Is(err, sql.ErrNoRows) {
		return r, command, false, nil
	}
	if err != nil {
		return r, command, false, err
	}
	if err = json.Unmarshal([]byte(result), &r); err != nil {
		return r, command, false, err
	}
	command, err = decodeConformanceCommand(raw)
	if err != nil {
		return r, command, false, err
	}
	_, _, hash, err := normalizeOperationCommand(id.Tenant, command)
	if err != nil || r.RequestHash != hash || r.TenantRef != id.Tenant || r.Action != conformanceReadAction || r.ResourceRef != conformanceReadResource {
		return r, command, false, errors.New("stored conformance receipt differs from command")
	}
	return r, command, true, nil
}
