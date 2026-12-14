package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/url"
	"path/filepath"
	"reflect"
	"strings"
	"time"
)

const manOldPolicy = "dfd42002663580035a950c06cc8798c68941af5083728f3ad7a80aa9af9f4fb6"
const manBootstrapAnnotation = "agent-town.re8ch.com/network-model-policy-v1"

type manBootstrapPlan struct {
	Profile, Actor, Runtime, User, Provider, Authorization, Generation string
	Handle, Before, After, Key, JournalUID, ConfigSHA                  string
	Until                                                              time.Time
	Fence                                                              manFence
	Proposal                                                           manProposal
}
type manBootstrapJournal struct {
	Plan    manBootstrapPlan
	Hash    string
	Started bool
	State   string
}
type manBootstrapReceipt struct {
	State      string    `json:"state"`
	PlanHash   string    `json:"planHash"`
	RuntimeUID string    `json:"runtimeUID"`
	FromPolicy string    `json:"fromPolicyHash"`
	ToPolicy   string    `json:"toPolicyHash"`
	ExpiresAt  time.Time `json:"expiresAt"`
}

func manBootstrapAction(action string) bool {
	return action == "network-model-plan" || action == "network-model-apply" || action == "network-model-status"
}
func manBootstrapHash(p manBootstrapPlan) string { b, _ := json.Marshal(p); return manHash(b) }
func manBootstrapReceiptFor(j manBootstrapJournal) manBootstrapReceipt {
	return manBootstrapReceipt{j.State, j.Hash, j.Plan.Runtime, j.Plan.Before, j.Plan.After, j.Plan.Until}
}
func manBootstrapRead(ctx context.Context, uid string) (map[string]any, managedCustodyRecord, manBootstrapJournal, error) {
	cm, rec, e := managedCustodyRead(ctx, "/api/v1/namespaces/re8ch-default/configmaps/managed-admin-session-"+uid)
	var j manBootstrapJournal
	if e != nil {
		return cm, rec, j, e
	}
	raw := asString(object(object(cm["metadata"])["annotations"]), manBootstrapAnnotation)
	if raw != "" && (manDecode(strings.NewReader(raw), 8192, &j) != nil || j.Hash != manBootstrapHash(j.Plan)) {
		return cm, rec, j, manBad
	}
	return cm, rec, j, nil
}
func manBootstrapSave(ctx context.Context, cm map[string]any, j manBootstrapJournal) error {
	// PUT preserves all custody data and annotations. RV/UID are never refreshed
	// after a conflict, and refresh/revoke preserve this metadata journal.
	b, e := json.Marshal(cm)
	if e != nil {
		return manBad
	}
	var body map[string]any
	if json.Unmarshal(b, &body) != nil {
		return manBad
	}
	meta := object(body["metadata"])
	if asString(meta, "uid") != j.Plan.JournalUID || asString(meta, "resourceVersion") == "" {
		return manBad
	}
	ann := object(meta["annotations"])
	if prior := asString(ann, manBootstrapAnnotation); prior != "" {
		var old manBootstrapJournal
		if manDecode(strings.NewReader(prior), 8192, &old) != nil || old.Hash != manBootstrapHash(old.Plan) {
			return manBad
		}
		if old.Hash != j.Hash {
			// Only an expired, provably undispatched plan can be replaced. Keep
			// its exact journal; an unknown native request is never reset.
			if old.Started || old.State != "planned" || old.Plan.Until.After(time.Now()) {
				return manBad
			}
			history := "agent-town.re8ch.com/network-model-plan-" + old.Hash[:32]
			if existing := asString(ann, history); existing != "" && existing != prior {
				return manBad
			}
			ann[history] = prior
		}
	}
	raw, _ := json.Marshal(j)
	ann[manBootstrapAnnotation] = string(raw)
	meta["annotations"] = ann
	_, e = agentCustodyKube(ctx, http.MethodPut, "/api/v1/namespaces/re8ch-default/configmaps/managed-admin-session-"+j.Plan.Runtime, body)
	return e
}
func manBootstrapLegacy(ctx context.Context, m managedCustodyMeta) error {
	_, lease, e := manLease(m, time.Now())
	if e != nil {
		return e
	}
	_, rec, _, e := manBootstrapRead(ctx, m.RuntimeUID)
	if e != nil {
		return e
	}
	scope, e := manGuestFence(rec, m, lease)
	if e != nil {
		return e
	}
	input := map[string]any{"scope": scope, "generation": m.RuntimeGeneration, "plan": m.PlanHash, "sessionId": m.SessionID, "lease": lease, "lock": filepath.Base(managedCubeLock), "archiveLegacy": true}
	b, _ := json.Marshal(input)
	return cubeCustodyCommand(ctx, "/sandbox/"+url.PathEscape(m.ProviderSandboxID)+"/49983", "exec /usr/bin/python3 -I -B - "+base64.StdEncoding.EncodeToString(b)+" >/dev/null 2>&1 <<'PY'\n"+manGuest+"\nPY")
}
func managedNetworkBootstrap(ctx context.Context, id identity, in agentCustodyTarget) (manBootstrapReceipt, error) {
	bad := func() (manBootstrapReceipt, error) { return manBootstrapReceipt{}, manBad }
	if id.Service || !id.PlatformAdmin || id.Tenant != "admin" || managedAdminAgentSubjects[id.Subject] || !organizationUser.MatchString(id.Subject) ||
		!manBootstrapAction(in.Action) || in.Apply != (in.Action == "network-model-apply") || len(in.Key) < 16 || len(in.Key) > 128 || !manID.MatchString(in.Key) {
		return bad()
	}
	if _, e := agentCustodyValidateTarget(ctx, in); e != nil {
		return bad()
	}
	ctx, cancel := context.WithTimeout(ctx, 65*time.Second)
	defer cancel()
	rows, e := manList(ctx)
	if e != nil {
		return bad()
	}
	var m managedCustodyMeta
	matches := 0
	for _, row := range rows {
		if row.RuntimeUID == in.UID {
			m = row
			matches++
		}
	}
	t, lease, e := manLease(m, time.Now())
	if matches != 1 || e != nil || t.UserID != in.UserID || t.Email != in.Email || t.SandboxID != in.SandboxID || t.Tenant != in.Tenant {
		return bad()
	}
	pins, e := manLoadPins()
	if e != nil {
		return bad()
	}
	check := func() (manFence, error) {
		p, e := manPermit(ctx, m)
		if e != nil || !reflect.DeepEqual(p, m) || !lease.After(time.Now()) {
			return manFence{}, manBad
		}
		return pins.guard(ctx, t, m)
	}
	fence, e := check()
	if e != nil {
		return bad()
	}
	cm, rec, j, e := manBootstrapRead(ctx, in.UID)
	if e != nil {
		return bad()
	}
	if _, e = manGuestFence(rec, m, lease); e != nil {
		return bad()
	}
	uid := asString(object(cm["metadata"]), "uid")
	if !organizationUser.MatchString(uid) {
		return bad()
	}
	key := manHash([]byte("network-model-v1\x00" + in.UID + "\x00" + in.Key))
	matchesPlan := func() bool {
		return j.Hash != "" && j.Plan.Profile == "tools-mail-to-model-v1" && j.Plan.Actor == id.Subject && j.Plan.Runtime == t.UID && j.Plan.User == t.UserID && j.Plan.Provider == t.SandboxID && j.Plan.Authorization == m.AuthorizationID && j.Plan.Generation == m.RuntimeGeneration && j.Plan.Fence == fence && j.Plan.JournalUID == uid && j.Plan.Key == key && j.Plan.After == manPolicy && j.Plan.ConfigSHA == manHash([]byte(manConfig)) && (j.Plan.Before == manOldPolicy || j.Plan.Before == manPolicy)
	}
	native := manKubectl{}
	current, e := native.get(ctx, t.SandboxID)
	if e != nil || !current.RestrictedHTTPS || current.SandboxID != t.SandboxID || !manID.MatchString(current.NetworkHandle) || (current.PolicyHash != manOldPolicy && current.PolicyHash != manPolicy) {
		return bad()
	}
	if in.Action == "network-model-plan" {
		if in.PlanHash != "" {
			return bad()
		}
		if j.Hash != "" {
			if matchesPlan() {
				return manBootstrapReceiptFor(j), nil
			}
			if j.Started || j.State != "planned" || j.Plan.Until.After(time.Now()) {
				return bad()
			}
		}
		until := time.Now().UTC().Add(90 * time.Second)
		if lease.Before(until) {
			until = lease
		}
		p := manBootstrapPlan{Profile: "tools-mail-to-model-v1", Actor: id.Subject, Runtime: t.UID, User: t.UserID, Provider: t.SandboxID, Authorization: m.AuthorizationID, Generation: m.RuntimeGeneration, Handle: current.NetworkHandle, Before: current.PolicyHash, After: manPolicy, Key: key, JournalUID: uid, ConfigSHA: manHash([]byte(manConfig)), Until: until, Fence: fence}
		intent := manIntent{Runtime: t.UID, User: t.UserID, Provider: t.SandboxID, Generation: m.RuntimeGeneration, Handle: p.Handle, Before: p.Before, Key: key, Fence: fence}
		preview, e := native.plan(ctx, intent)
		if e != nil {
			return bad()
		}
		p.Proposal, e = manPreview(preview, intent, time.Now())
		if e != nil {
			return bad()
		}
		f, e := check()
		if e != nil || f != fence {
			return bad()
		}
		j = manBootstrapJournal{Plan: p, Hash: manBootstrapHash(p), State: "planned"}
		if manBootstrapSave(ctx, cm, j) != nil {
			return bad()
		}
		return manBootstrapReceiptFor(j), nil
	}
	if !matchesPlan() || (in.PlanHash != "" && in.PlanHash != j.Hash) || (in.Action == "network-model-apply" && in.PlanHash != j.Hash) || current.NetworkHandle != j.Plan.Handle {
		return bad()
	}
	if j.State == "completed" {
		if current.PolicyHash != manPolicy {
			return bad()
		}
		return manBootstrapReceiptFor(j), nil
	}
	if !j.Started {
		if in.Action == "network-model-status" {
			return manBootstrapReceiptFor(j), nil
		}
		if !j.Plan.Until.After(time.Now()) {
			return bad()
		}
		f, e := check()
		if e != nil || f != fence {
			return bad()
		}
		j.Started = true
		j.State = "result_unknown"
		if manBootstrapSave(ctx, cm, j) != nil {
			return bad()
		}
		if current.PolicyHash == manOldPolicy {
			f, e = check()
			if e != nil || f != fence {
				return bad()
			}
			intent := manIntent{Runtime: t.UID, User: t.UserID, Provider: t.SandboxID, Generation: m.RuntimeGeneration, Handle: j.Plan.Handle, Before: j.Plan.Before, Key: j.Plan.Key, Fence: fence, Proposal: j.Plan.Proposal}
			// Exactly one dispatch after durable intent. Neither status nor a repeated
			// apply reissues it, even if the transport result or following GET is lost.
			_ = native.apply(ctx, intent)
		}
		current, e = native.get(ctx, t.SandboxID)
		if e != nil {
			return bad()
		}
	}
	if current.PolicyHash != manPolicy || current.SandboxID != t.SandboxID || current.NetworkHandle != j.Plan.Handle || !current.RestrictedHTTPS {
		return manBootstrapReceiptFor(j), nil
	}
	f, e := check()
	if e != nil || f != fence {
		return bad()
	}
	// Old public endpoint bytes are archived; no lease or session is fabricated.
	// The unchanged normal worker subsequently publishes fresh0600 dial metadata.
	if manBootstrapLegacy(ctx, m) != nil {
		j.State = "migrated_archive_pending"
	} else {
		j.State = "completed"
	}
	f, e = check()
	if e != nil || f != fence {
		return bad()
	}
	cm, _, latest, e := manBootstrapRead(ctx, in.UID)
	if e != nil || latest.Hash != j.Hash || !latest.Started {
		return bad()
	}
	if manBootstrapSave(ctx, cm, j) != nil {
		return bad()
	}
	return manBootstrapReceiptFor(j), nil
}
