package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strconv"
	"strings"
	"time"
)

var managedCustodyError = errors.New("managed authorization custody unavailable")
var managedCustodyPermit = managedCustodyPermitHTTP
var managedCustodySink = managedAdminCube
var managedCustodyVerifyIssued = managedCubeVerify
var managedCustodyServiceSecret = func(ctx context.Context) (string, error) {
	return kubeSecretValue(ctx, "credential-broker", "agent-session-custody-service", "token")
}

type managedCustodyInput struct {
	Action  string               `json:"action"`
	Target  agentCustodyTarget   `json:"target"`
	Receipt managedCustodyMeta   `json:"receipt"`
	Session *agentCustodySession `json:"session,omitempty"`
}
type managedCustodyRecord struct {
	Target   agentCustodyTarget     `json:"target"`
	Meta     managedCustodyMeta     `json:"metadata"`
	Evidence managedCustodyEvidence `json:"evidence"`
	Previous *managedCustodyRecord  `json:"previous,omitempty"`
}

func managedCustodyPermitHTTP(ctx context.Context, action string, in managedCustodyMeta) (managedCustodyMeta, error) {
	var out struct {
		managedCustodyMeta
		Authorized bool `json:"authorized"`
	}
	key := os.Getenv("MANAGED_ADMIN_AGENT_SERVICE_ROLE_KEY")
	if key == "" {
		return out.managedCustodyMeta, managedCustodyError
	}
	payload, _ := json.Marshal(map[string]any{"p_action": action, "p_authorization_id": in.AuthorizationID, "p_expected_version": in.Version})
	endpoint := "http://supabase-identity-rest.supabase-identity.svc:3000/rpc/managed_admin_agent_runtime_permit"
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, endpoint, bytes.NewReader(payload))
	if err != nil {
		return out.managedCustodyMeta, managedCustodyError
	}
	req.Header.Set("Authorization", "Bearer "+key)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Content-Profile", "api")
	req.Header.Set("Accept-Profile", "api")
	client := &http.Client{Timeout: 5 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return out.managedCustodyMeta, managedCustodyError
	}
	defer resp.Body.Close()
	d := json.NewDecoder(io.LimitReader(resp.Body, 16384))
	d.DisallowUnknownFields()
	if resp.StatusCode != 200 || d.Decode(&out) != nil || d.Decode(new(any)) != io.EOF || !out.Authorized {
		return out.managedCustodyMeta, managedCustodyError
	}
	return out.managedCustodyMeta, nil
}
func (s *server) managedAgentCustodyHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	fail := func(code int) { writeJSON(w, code, map[string]string{"error": "managed_agent_custody_rejected"}) }
	if r.TLS == nil && r.Header.Get("X-Forwarded-Proto") != "https" {
		fail(401)
		return
	}
	secret, err := managedCustodyServiceSecret(r.Context())
	supplied := r.Header.Get("X-RE8CH-Custody-Service-Token")
	if err != nil || secret == "" || subtle.ConstantTimeCompare([]byte(secret), []byte(supplied)) != 1 {
		fail(401)
		return
	}
	r.Body = http.MaxBytesReader(w, r.Body, 48000)
	d := json.NewDecoder(r.Body)
	d.DisallowUnknownFields()
	var in managedCustodyInput
	if d.Decode(&in) != nil || d.Decode(new(any)) != io.EOF {
		fail(400)
		return
	}
	bearer := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
	serviceKey := os.Getenv("MANAGED_ADMIN_AGENT_SERVICE_ROLE_KEY")
	service := serviceKey != "" && subtle.ConstantTimeCompare([]byte(serviceKey), []byte(bearer)) == 1
	actor := ""
	if service {
		if in.Action != "authorize-refresh" && in.Action != "authorize-status" && in.Action != "authorize-revoke" {
			fail(403)
			return
		}
	} else {
		id, e := agentCustodyAuthenticate(r.Context(), s, bearer)
		if e != nil || id.Service || !id.PlatformAdmin || id.Tenant != "admin" || managedAdminAgentSubjects[id.Subject] {
			fail(403)
			return
		}
		actor = id.Subject
	}
	result, err := s.managedAgentCustody(r.Context(), actor, in)
	if err != nil {
		fail(409)
		return
	}
	writeJSON(w, 200, result)
}
func managedCustodyRead(ctx context.Context, path string) (map[string]any, managedCustodyRecord, error) {
	current, err := agentCustodyKube(ctx, http.MethodGet, path, nil)
	var rec managedCustodyRecord
	if err != nil {
		return nil, rec, err
	}
	if json.Unmarshal([]byte(asString(object(current["data"]), "record")), &rec) != nil {
		return nil, rec, managedCustodyError
	}
	return current, rec, nil
}
func managedCustodyMissing(err error) bool {
	var status kubeResponseError
	return errors.As(err, &status) && status.Status == 404
}
func managedEvidence(m managedCustodyMeta) managedCustodyEvidence {
	return managedCustodyEvidence{managedCustodyFence: m.managedCustodyFence, State: m.State, RuntimeGeneration: m.RuntimeGeneration, PlanHash: m.PlanHash, ExpiresAt: m.ExpiresAt, PreviousRevision: m.PreviousRevision, PreviousPlanHash: m.PreviousPlanHash, PreviousExpiresAt: m.PreviousExpiresAt, Revision: m.Revision, SessionID: m.SessionID}
}

// Closed evidence deliberately omits positive-session fields. Normalize only
// that closed predecessor, and compare timestamps as instants across JSON/SQL.
func managedCustodyPredecessor(state, hash, expiry string) (string, string, error) {
	closed := state == "revoked" || state == "expired"
	if hash == "" && closed {
		hash = fmt.Sprintf("%x", sha256.Sum256(nil))
	}
	if expiry == "" && closed {
		expiry = time.Unix(0, 0).UTC().Format(time.RFC3339Nano)
	}
	instant, err := time.Parse(time.RFC3339Nano, expiry)
	if !managedHash(hash) || err != nil {
		return "", "", managedCustodyError
	}
	return hash, instant.UTC().Format(time.RFC3339Nano), nil
}
func managedCustodyTargetMatches(m managedCustodyMeta, t agentCustodyTarget) bool {
	return m.UserID == t.UserID && m.RuntimeUID == t.UID && m.ProviderSandboxID == t.SandboxID && m.ExpectedEmail == t.Email && m.OrganizationRef == "re8ch" && t.Tenant == "re8ch" && m.AgentManaged && t.Managed && m.LoginMethod == "one-time-link" && t.LoginMethod == "one-time-link" && t.Action == "authorize" && m.Purpose == "managed-admin-agent" && managedAdminAgentSubjects[t.UserID] && organizationUser.MatchString(m.AuthorizationID) && organizationUser.MatchString(m.ActorUserID) && m.ActorUserID != t.UserID && !managedAdminAgentSubjects[m.ActorUserID] && m.Version > 0 && m.LoginStarted != nil && m.CustodyRef == "credential://agent-session/"+t.UID
}
func (s *server) managedAgentCustody(ctx context.Context, actor string, in managedCustodyInput) (managedCustodyEvidence, error) {
	bad := func() (managedCustodyEvidence, error) { return managedCustodyEvidence{}, managedCustodyError }
	if (in.Action == "authorize-plan" || in.Action == "authorize-reserve" || in.Action == "authorize-seal") && (len(in.Target.Key) < 16 || len(in.Target.Key) > 128) {
		return bad()
	}
	switch in.Action {
	case "authorize-plan", "authorize-reserve", "authorize-seal", "authorize-status", "authorize-revoke", "authorize-refresh":
	default:
		return bad()
	}
	m, err := managedCustodyPermit(ctx, in.Action, in.Receipt)
	if err != nil || m.managedCustodyFence != in.Receipt.managedCustodyFence || !managedCustodyTargetMatches(m, in.Target) || (actor != "" && actor != m.ActorUserID) {
		return bad()
	}
	boundary, err := agentCustodyValidateTargetMode(ctx, in.Target, in.Action != "authorize-revoke")
	if err != nil {
		return bad()
	}
	tsi, err := agentCustodyKube(ctx, http.MethodGet, "/apis/tenancy.re8ch.com/v1alpha1/namespaces/re8ch-default/tenantserviceinstances/"+boundary.Name, nil)
	if err != nil {
		return bad()
	}
	generation := fmt.Sprintf("%v", object(tsi["metadata"])["generation"])
	if _, err = strconv.ParseUint(generation, 10, 64); err != nil {
		return bad()
	}
	if m.RuntimeGeneration != "" && m.RuntimeGeneration != generation {
		previous, pe := strconv.ParseUint(m.RuntimeGeneration, 10, 64)
		actual, ae := strconv.ParseUint(generation, 10, 64)
		if in.Action != "authorize-revoke" || pe != nil || ae != nil || actual < previous {
			return bad()
		}
	}
	if m.RuntimeGeneration == "" {
		m.RuntimeGeneration = generation
	}
	path := "/api/v1/namespaces/re8ch-default/configmaps/managed-admin-session-" + in.Target.UID
	current, rec, readErr := managedCustodyRead(ctx, path)
	if readErr != nil && !managedCustodyMissing(readErr) {
		return bad()
	}
	now := time.Now().UTC()
	deadline, e1 := time.Parse(time.RFC3339, m.ExpiresAt)
	grant, e2 := time.Parse(time.RFC3339, m.GrantExpiresAt)
	if e1 != nil || e2 != nil || (in.Action != "authorize-revoke" && (!deadline.After(now) || deadline.After(grant) || grant.After(now.Add(24*time.Hour)))) {
		return bad()
	}
	update := func() error {
		raw, _ := json.Marshal(rec)
		body := map[string]any{"apiVersion": "v1", "kind": "ConfigMap", "metadata": map[string]any{"name": "managed-admin-session-" + in.Target.UID, "namespace": "re8ch-default", "labels": map[string]string{"app.kubernetes.io/managed-by": "managed-admin-agent-custody"}}, "data": map[string]string{"record": string(raw)}}
		method := http.MethodPost
		url := "/api/v1/namespaces/re8ch-default/configmaps"
		if current != nil {
			body["metadata"] = current["metadata"]
			method = http.MethodPut
			url = path
		}
		next, e := agentCustodyKube(ctx, method, url, body)
		if e == nil {
			current = next
		}
		return e
	}
	if in.Action == "authorize-plan" {
		if in.Session != nil {
			return bad()
		}
		previousRevision := "absent"
		previousHash := fmt.Sprintf("%x", sha256.Sum256(nil))
		previousExpiry := time.Unix(0, 0).UTC().Format(time.RFC3339)
		if current != nil {
			if rec.Evidence.State != "revoked" && rec.Evidence.State != "expired" {
				return bad()
			}
			previousRevision = asString(object(current["metadata"]), "resourceVersion")
			previousHash, previousExpiry, err = managedCustodyPredecessor(rec.Evidence.State, rec.Evidence.PlanHash, rec.Evidence.ExpiresAt)
			if err != nil {
				return bad()
			}
			if previousRevision == "" {
				return bad()
			}
		}
		if current == nil {
			legacy, le := agentCustodyKube(ctx, http.MethodGet, "/api/v1/namespaces/re8ch-default/configmaps/agent-session-"+in.Target.UID, nil)
			if le == nil {
				var old agentCustodyRecord
				if json.Unmarshal([]byte(asString(object(legacy["data"]), "record")), &old) != nil || old.Target.UserID != in.Target.UserID || old.Target.UID != in.Target.UID || old.Target.SandboxID != in.Target.SandboxID || old.Receipt.Expires.After(now) || (old.Receipt.State != "sealed" && old.Receipt.State != "revoked") {
					return bad()
				}
				previousRevision = "legacy:" + asString(object(legacy["metadata"]), "resourceVersion")
				if previousRevision == "legacy:" {
					return bad()
				}
				previousHash = old.Receipt.PlanHash
				previousExpiry = old.Receipt.Expires.UTC().Format(time.RFC3339Nano)
			} else if !managedCustodyMissing(le) {
				return bad()
			}
		}
		m.RuntimeGeneration = generation
		m.PreviousRevision = previousRevision
		m.PreviousPlanHash = previousHash
		m.PreviousExpiresAt = previousExpiry
		m.State = "planned"
		raw, _ := json.Marshal(struct {
			Meta managedCustodyMeta
			Key  string
		}{m, in.Target.Key})
		m.PlanHash = fmt.Sprintf("%x", sha256.Sum256(raw))
		return managedEvidence(m), nil
	}
	if in.Action == "authorize-reserve" {
		if in.Session != nil || !managedHash(m.PlanHash) || m.PreviousRevision == "" {
			return bad()
		}
		if current != nil && rec.Meta.AuthorizationID == m.AuthorizationID {
			if rec.Evidence.State == "reserved" && rec.Meta.PlanHash == m.PlanHash {
				proof := rec.Evidence
				proof.Version = m.Version
				return proof, nil
			}
			return bad()
		}
		if current == nil {
			if m.PreviousRevision != "absent" && !strings.HasPrefix(m.PreviousRevision, "legacy:") {
				return bad()
			}
		} else {
			previousHash, previousExpiry, priorErr := managedCustodyPredecessor(rec.Evidence.State, rec.Evidence.PlanHash, rec.Evidence.ExpiresAt)
			expectedHash, expectedExpiry, expectedErr := managedCustodyPredecessor("", m.PreviousPlanHash, m.PreviousExpiresAt)
			if priorErr != nil || expectedErr != nil || asString(object(current["metadata"]), "resourceVersion") != m.PreviousRevision || previousHash != expectedHash || previousExpiry != expectedExpiry {
				return bad()
			}
		}
		var previous *managedCustodyRecord
		if current != nil {
			copy := rec
			previous = &copy
		}
		rec = managedCustodyRecord{Target: in.Target, Meta: m, Evidence: managedEvidence(m), Previous: previous}
		rec.Evidence.State = "authorizing"
		if update() != nil {
			return bad()
		}
		if m.PreviousRevision == "absent" {
			_, legacyErr := agentCustodyKube(ctx, http.MethodGet, "/api/v1/namespaces/re8ch-default/configmaps/agent-session-"+in.Target.UID, nil)
			if !managedCustodyMissing(legacyErr) {
				return bad()
			}
		}
		if strings.HasPrefix(m.PreviousRevision, "legacy:") {
			legacy, e := agentCustodyKube(ctx, http.MethodGet, "/api/v1/namespaces/re8ch-default/configmaps/agent-session-"+in.Target.UID, nil)
			if e != nil || asString(object(legacy["metadata"]), "resourceVersion") != strings.TrimPrefix(m.PreviousRevision, "legacy:") {
				return bad()
			}
			if _, _, e = managedCustodySink(ctx, "legacy-cleanup", in.Target, m, nil); e != nil {
				return bad()
			}
		}
		rec.Evidence.State = "reserved"
		if update() != nil {
			return bad()
		}
		rec.Evidence.Revision = asString(object(current["metadata"]), "resourceVersion")
		return rec.Evidence, nil
	}
	if in.Action == "authorize-revoke" && current == nil {
		if m.LoginStarted != nil && *m.LoginStarted {
			return bad()
		}
		rec = managedCustodyRecord{Target: in.Target, Meta: m, Evidence: managedEvidence(m)}
		rec.Evidence.State = "revoking"
		if update() != nil {
			return bad()
		}
	}
	if current == nil || rec.Target.UserID != in.Target.UserID || rec.Target.UID != in.Target.UID || (in.Target.Key != "" && rec.Target.Key != in.Target.Key) || rec.Meta.AuthorizationID != m.AuthorizationID || rec.Meta.PlanHash != m.PlanHash || rec.Meta.ActorUserID != m.ActorUserID || m.Version < rec.Meta.Version {
		return bad()
	}
	if in.Action == "authorize-status" {
		proof := rec.Evidence
		proof.Version = m.Version
		proof.Revision = asString(object(current["metadata"]), "resourceVersion")
		if proof.State == "sealed" || proof.State == "sealing" || proof.State == "refreshing" {
			sid, expiry, e := managedCustodySink(ctx, "status", in.Target, rec.Meta, nil)
			if e != nil || sid != rec.Meta.SessionID || (!expiry.After(now)) {
				return bad()
			}
			proof.State = "sealed"
			proof.SessionID = sid
			proof.ExpiresAt = expiry.UTC().Format(time.RFC3339Nano)
			if rec.Evidence.State != "sealed" {
				rec.Evidence = proof
				rec.Meta.ExpiresAt = proof.ExpiresAt
				if update() != nil {
					return bad()
				}
				proof.Revision = asString(object(current["metadata"]), "resourceVersion")
			}
		}
		return proof, nil
	}
	action := ""
	switch in.Action {
	case "authorize-seal":
		if in.Session == nil || rec.Evidence.State != "reserved" {
			return bad()
		}
		sid, _, verifyErr := managedCustodyVerifyIssued(ctx, in.Target, *in.Session)
		if verifyErr != nil || !organizationUser.MatchString(sid) {
			return bad()
		}
		m.SessionID = sid
		action = "seal"
	case "authorize-refresh":
		if in.Session != nil || rec.Evidence.State != "sealed" || m.SessionID != rec.Evidence.SessionID {
			return bad()
		}
		action = "refresh"
	case "authorize-revoke":
		if m.LoginStarted != nil && *m.LoginStarted && rec.Meta.SessionID == "" {
			return bad()
		}
		if in.Session != nil {
			return bad()
		}
		if rec.Evidence.State == "revoked" {
			if rec.Meta.Version != m.Version {
				rec.Meta = m
				rec.Evidence.Version = m.Version
				v := m.Version
				rec.Evidence.FencedThroughVersion = &v
				if update() != nil {
					return bad()
				}
			}
			proof := rec.Evidence
			proof.Revision = asString(object(current["metadata"]), "resourceVersion")
			return proof, nil
		}
		action = "revoke"
	}
	rec.Meta = m
	rec.Evidence = managedEvidence(m)
	if action == "seal" || action == "refresh" {
		rec.Evidence.PreviousRevision = m.Revision
		rec.Evidence.PreviousPlanHash = m.PlanHash
		rec.Evidence.PreviousExpiresAt = m.ExpiresAt
	}
	rec.Evidence.State = map[string]string{"seal": "sealing", "refresh": "refreshing", "revoke": "revoking"}[action]
	if update() != nil {
		return bad()
	}
	sid, expiry, sinkErr := managedCustodySink(ctx, action, in.Target, m, in.Session)
	if sinkErr != nil {
		return bad()
	} // Unknown result retains the in-flight state; never remint or blind logout.
	if action == "revoke" {
		rec.Evidence = managedCustodyEvidence{managedCustodyFence: m.managedCustodyFence, State: "revoked", RuntimeGeneration: generation}
		closed := true
		version := m.Version
		rec.Evidence.KnownSessionsClosed = &closed
		rec.Evidence.FencedThroughVersion = &version
	} else {
		if sid == "" || sid != m.SessionID || !expiry.After(now) || expiry.After(grant) {
			return bad()
		}
		rec.Evidence.State = "sealed"
		rec.Evidence.SessionID = sid
		rec.Evidence.ExpiresAt = expiry.UTC().Format(time.RFC3339Nano)
		rec.Meta.ExpiresAt = rec.Evidence.ExpiresAt
	}
	if update() != nil {
		return bad()
	}
	rec.Evidence.Revision = asString(object(current["metadata"]), "resourceVersion")
	return rec.Evidence, nil
}
