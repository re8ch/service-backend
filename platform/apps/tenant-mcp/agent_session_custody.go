package main

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

// Custody receipts contain no credential material. Session bytes may only cross
// the private sink boundary, never request diagnostics or ordinary tool output.
type agentCustodyTarget struct {
	UserID      string `json:"userId"`
	Email       string `json:"expectedEmail"`
	Tenant      string `json:"organizationRef"`
	UID         string `json:"runtimeUID"`
	SandboxID   string `json:"providerSandboxId"`
	Managed     bool   `json:"agentManaged"`
	Apply       bool   `json:"apply"`
	PlanHash    string `json:"planHash,omitempty"`
	Key         string `json:"idempotencyKey"`
	Action      string `json:"action,omitempty"`
	LoginMethod string `json:"loginMethod,omitempty"`
}
type agentCustodyReceipt struct {
	State             string    `json:"state"`
	PlanHash          string    `json:"planHash"`
	Ref               string    `json:"custodyRef"`
	Expires           time.Time `json:"expiresAt"`
	Revision          string    `json:"revision,omitempty"`
	PreviousRevision  string    `json:"previousRevision,omitempty"`
	PreviousPlanHash  string    `json:"previousPlanHash,omitempty"`
	PreviousExpiresAt time.Time `json:"previousExpiresAt,omitempty"`
}
type agentCustodySession struct {
	Access    string `json:"access_token"`
	Refresh   string `json:"refresh_token"`
	ExpiresIn int64  `json:"expires_in"`
}
type agentCustodyInput struct {
	Action  string               `json:"action"`
	Target  agentCustodyTarget   `json:"target"`
	Receipt agentCustodyReceipt  `json:"receipt"`
	Session *agentCustodySession `json:"session,omitempty"`
}
type agentCustodyRecord struct {
	Target    agentCustodyTarget   `json:"target"`
	Actor     string               `json:"actor"`
	Receipt   agentCustodyReceipt  `json:"receipt"`
	Previous  *agentCustodyRecord  `json:"previous,omitempty"`
	Cancelled *agentCustodyReceipt `json:"cancelled,omitempty"`
}
type agentCustodyBoundary struct {
	Name    string             `json:"instance"`
	Mailbox string             `json:"mailboxInstance"`
	Target  agentCustodyTarget `json:"target"`
}

var agentCustodyKube = kubeRequest
var custodyCubeCheck = cubeCustodyControl
var agentCustodySink = cubeAgentCustodySink
var agentCustodyLogoutIssued = cubeCustodyLogout
var agentCustodyAuthenticate = func(ctx context.Context, s *server, token string) (identity, error) {
	return s.authenticate(ctx, token, "admin")
}
var agentCustodyVerifySession = func(ctx context.Context, s *server, token string) (identity, error) {
	return s.verifySupabase(ctx, token)
}

func (s *server) agentSessionCustodyHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	fail := func(code int) { writeJSON(w, code, map[string]string{"error": "agent_session_custody_rejected"}) }
	// Forwarded proto is accepted only with the independent server-held service
	// credential; the public edge terminates TLS before this application listener.
	if r.TLS == nil && r.Header.Get("X-Forwarded-Proto") != "https" {
		fail(401)
		return
	}
	secret, err := kubeSecretValue(r.Context(), "credential-broker", "agent-session-custody-service", "token")
	supplied := r.Header.Get("X-RE8CH-Custody-Service-Token")
	if err != nil || secret == "" || subtle.ConstantTimeCompare([]byte(secret), []byte(supplied)) != 1 {
		fail(401)
		return
	}
	bearer := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
	actor, err := agentCustodyAuthenticate(r.Context(), s, bearer)
	if err != nil || actor.Subject == "" || actor.Tenant != "admin" || !actor.PlatformAdmin || actor.Service {
		fail(403)
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 48000)
	decoder := json.NewDecoder(r.Body)
	decoder.DisallowUnknownFields()
	var input agentCustodyInput
	if decoder.Decode(&input) != nil || decoder.Decode(new(any)) != io.EOF {
		fail(400)
		return
	}
	receipt, err := s.agentSessionCustody(r.Context(), actor, input)
	if err != nil {
		fail(409)
		return
	}
	writeJSON(w, 200, receipt)
}

func agentCustodyValidateTarget(ctx context.Context, t agentCustodyTarget) (agentCustodyBoundary, error) {
	return agentCustodyValidateTargetMode(ctx, t, true)
}
func agentCustodyValidateTargetMode(ctx context.Context, t agentCustodyTarget, requireReady bool) (agentCustodyBoundary, error) {
	return validateCustodyBoundary(ctx, t, requireReady, false)
}
func validateCustodyBoundary(ctx context.Context, t agentCustodyTarget, requireReady, ordinary bool) (agentCustodyBoundary, error) {
	if t.LoginMethod != "" && t.LoginMethod != "password" && t.LoginMethod != "one-time-link" {
		return agentCustodyBoundary{}, errors.New("unsupported login method")
	}
	var boundaries []agentCustodyBoundary
	if json.Unmarshal([]byte(os.Getenv("AGENT_SESSION_CUSTODY_TARGETS")), &boundaries) != nil {
		return agentCustodyBoundary{}, errors.New("custody targets unavailable")
	}
	var selected *agentCustodyBoundary
	for n := range boundaries {
		b := &boundaries[n]
		if b.Target.UID == t.UID {
			selected = b
			break
		}
	}
	if independentReceiver(ctx) && (selected != nil || !ordinary || len(boundaries) == 0) {
		return agentCustodyBoundary{}, errors.New("target outside independent enrollment")
	}
	dynamic := selected == nil && ordinary
	if dynamic {
		b, err := discoverOrdinaryBoundary(ctx, t, boundaries)
		if err != nil {
			return agentCustodyBoundary{}, err
		}
		selected = &b
	}
	if selected == nil || !t.Managed || t.Tenant != selected.Target.Tenant || t.UserID != selected.Target.UserID || t.Email != selected.Target.Email || t.SandboxID != selected.Target.SandboxID || !organizationUser.MatchString(t.UserID) || !organizationUser.MatchString(t.UID) || !tenantName.MatchString(t.Tenant) {
		return agentCustodyBoundary{}, errors.New("target mismatch")
	}
	names := []string{selected.Name}
	if selected.Mailbox != "" {
		names = append(names, selected.Mailbox)
	}
	for _, name := range names {
		if !kubernetesName.MatchString(name) {
			return agentCustodyBoundary{}, errors.New("invalid target")
		}
		v, err := agentCustodyKube(ctx, http.MethodGet, "/apis/tenancy.re8ch.com/v1alpha1/namespaces/re8ch-default/tenantserviceinstances/"+name, nil)
		if err != nil {
			return agentCustodyBoundary{}, errors.New("target unavailable")
		}
		spec, meta, status := object(v["spec"]), object(v["metadata"]), object(v["status"])
		if dynamic && (meta["name"] != name || (requireReady && (meta["deletionTimestamp"] != nil || meta["generation"] == nil || meta["generation"] != status["observedGeneration"]))) {
			return agentCustodyBoundary{}, errors.New("stale custody target")
		}
		lifecycle := asString(spec, "lifecycle")
		allowedLifecycle := lifecycle == "Requested" || (!requireReady && (lifecycle == "Suspended" || lifecycle == "Deleting"))
		if asString(spec, "tenantRef") != t.Tenant || !allowedLifecycle || object(meta["labels"])["tenancy.re8ch.com/tenant"] != t.Tenant {
			return agentCustodyBoundary{}, errors.New("target ownership mismatch")
		}
		if name == selected.Name {
			if asString(meta, "uid") != t.UID || asString(spec, "serviceClass") != "sandbox.runtime.v1" || (requireReady && !sandboxAccessReady(v)) || asString(object(status["access"]), "providerSandboxId") != t.SandboxID {
				return agentCustodyBoundary{}, errors.New("runtime not ready")
			}
		} else if asString(spec, "serviceClass") != "collaboration.stalwart.v1" || asString(object(spec["parameters"]), "identityUserRef") != t.UserID || asString(object(status["access"]), "email") != t.Email {
			return agentCustodyBoundary{}, errors.New("mailbox owner mismatch")
		}
	}
	return *selected, nil
}

func (s *server) agentSessionCustody(ctx context.Context, actor identity, in agentCustodyInput) (agentCustodyReceipt, error) {
	bad := errors.New("custody boundary mismatch")
	if actor.Subject == "" || actor.Service && in.Action != "revoke" || !actor.Service && (!actor.PlatformAdmin || actor.Tenant != "admin" || actor.Subject == in.Target.UserID) {
		return agentCustodyReceipt{}, bad
	}
	if _, err := ordinaryCustodyTarget(ctx, in.Target, in.Action != "revoke"); err != nil {
		return agentCustodyReceipt{}, err
	}
	if (in.Action == "plan" || in.Action == "reserve") && in.Target.LoginMethod == "one-time-link" {
		if err := custodyCubeCheck(ctx, in.Target, false); err != nil {
			return agentCustodyReceipt{}, err
		}
	}
	expectedRef := "credential://agent-session/" + in.Target.UID
	now := time.Now().UTC()
	if strings.HasPrefix(in.Action, "renew-") || in.Action == "reseal" {
		return s.agentSessionRenewCustody(ctx, actor, in)
	}
	if in.Target.Key == "" || len(in.Target.Key) > 128 || len(in.Receipt.PlanHash) != 64 || in.Receipt.Ref != expectedRef || (in.Action != "revoke" && !in.Receipt.Expires.After(now)) || in.Receipt.Expires.After(now.Add(time.Hour)) {
		return agentCustodyReceipt{}, bad
	}
	name := "agent-session-" + in.Target.UID
	path := "/api/v1/namespaces/re8ch-default/configmaps/" + name
	current, getErr := agentCustodyKube(ctx, http.MethodGet, path, nil)
	var record agentCustodyRecord
	if getErr != nil {
		var status kubeResponseError
		if !errors.As(getErr, &status) || status.Status != 404 {
			return agentCustodyReceipt{}, errors.New("custody metadata unavailable")
		}
	}
	if getErr == nil {
		if json.Unmarshal([]byte(asString(object(current["data"]), "record")), &record) != nil || !sameAgentCustodyOwner(record.Target, in.Target) {
			return agentCustodyReceipt{}, bad
		}
	}
	receipt := in.Receipt
	switch in.Action {
	case "plan":
		if in.Session != nil {
			return agentCustodyReceipt{}, bad
		}
		receipt.State = "planned"
		return receipt, nil
	case "reserve":
		if in.Session != nil || in.Receipt.State != "reserved" {
			return agentCustodyReceipt{}, bad
		}
		if getErr == nil {
			if record.Target.Key == in.Target.Key && record.Actor == actor.Subject && record.Receipt.PlanHash == receipt.PlanHash && record.Receipt.State == "reserved" {
				return record.Receipt, nil
			}
			return agentCustodyReceipt{}, bad
		}
		receipt.State = "reserved"
		record = agentCustodyRecord{Target: in.Target, Actor: actor.Subject, Receipt: receipt}
		data, _ := json.Marshal(record)
		_, err := agentCustodyKube(ctx, http.MethodPost, "/api/v1/namespaces/re8ch-default/configmaps", map[string]any{"apiVersion": "v1", "kind": "ConfigMap", "metadata": map[string]any{"name": name, "namespace": "re8ch-default", "labels": map[string]string{"app.kubernetes.io/managed-by": "agent-session-custody"}}, "data": map[string]string{"record": string(data)}})
		return receipt, err
	case "seal", "revoke":
		if getErr != nil || record.Actor != actor.Subject || record.Target.Key != in.Target.Key || record.Receipt.PlanHash != receipt.PlanHash || !record.Receipt.Expires.Equal(receipt.Expires) || record.Receipt.Ref != receipt.Ref {
			return agentCustodyReceipt{}, bad
		}
		if in.Action == "seal" {
			if record.Receipt.State == "sealed" {
				return record.Receipt, nil
			}
			if record.Receipt.State != "reserved" || in.Session == nil || in.Session.Access == "" || in.Session.Refresh == "" || in.Session.ExpiresIn <= 0 {
				return agentCustodyReceipt{}, bad
			}
			user, err := agentCustodyVerifySession(ctx, s, in.Session.Access)
			if err != nil || user.Subject != in.Target.UserID {
				return agentCustodyReceipt{}, bad
			}
			// Claim the CAS before external I/O. A crash cannot permit a second seal;
			// recovery must explicitly revoke this receipt before reserving another.
			record.Receipt.State = "sealing"
		} else {
			if in.Session != nil {
				return agentCustodyReceipt{}, bad
			}
			record.Receipt.State = "revoking"
		}
		update := func() error {
			data, _ := json.Marshal(record)
			current["data"] = map[string]string{"record": string(data)}
			next, err := agentCustodyKube(ctx, http.MethodPut, path, current)
			if err == nil {
				current = next
			}
			return err
		}
		if err := update(); err != nil {
			return agentCustodyReceipt{}, err
		}
		if err := agentCustodySink(ctx, in.Action, in.Target, record.Receipt, in.Session); err != nil {
			if in.Action == "seal" {
				agentCustodyCompensate(ctx, in.Target, record.Receipt, in.Session)
			}
			record.Receipt.State = "recovery_required"
			_ = update()
			return agentCustodyReceipt{}, errors.New("custody recovery required")
		}
		if in.Action == "seal" {
			record.Receipt.State = "sealed"
		} else {
			record.Receipt.State = "revoked"
		}
		if err := update(); err != nil {
			if in.Action == "seal" {
				// The expiry worker may have won the metadata CAS before a
				// buffered sink write completed. Compensate here, independently
				// of the gateway request, then let expiry recheck residuals.
				agentCustodyCompensate(ctx, in.Target, record.Receipt, in.Session)
			}
			return agentCustodyReceipt{}, errors.New("custody finalization requires recovery")
		}
		return record.Receipt, nil
	default:
		return agentCustodyReceipt{}, bad
	}
}

func agentCustodyCompensate(ctx context.Context, target agentCustodyTarget, receipt agentCustodyReceipt, session *agentCustodySession) {
	cleanup, cancel := context.WithTimeout(context.WithoutCancel(ctx), 60*time.Second)
	defer cancel()
	// The original verified session remains in owner memory even if a partial
	// upload cannot be decoded. Revoke it before attempting private-file cleanup.
	if session != nil {
		_ = agentCustodyLogoutIssued(cleanup, target, *session)
	}
	_ = agentCustodySink(cleanup, "revoke", target, receipt, nil)
}
