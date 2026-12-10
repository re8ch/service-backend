package main

import (
	"bytes"
	"context"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"os"
	"reflect"
	"regexp"
	"strings"
	"sync"
	"time"
	"unicode/utf8"
)

const maeContract = "re8ch-managed-event-v1"
const maeAgent = "centurion-aurora"

var maeDispatchMu sync.Mutex
var maeTaskRef = regexp.MustCompile(`^[a-z0-9][a-z0-9:/._-]{7,159}$`)
var maeSHA = regexp.MustCompile(`^[a-f0-9]{40}$`)
var maeCredentialText = regexp.MustCompile(`sk-[A-Za-z0-9_-]{24,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|Bearer [A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.`)
var maeEventID = regexp.MustCompile(`^codex-[a-f0-9]{40}$`)
var maeOwners = map[string]bool{"re8ch/service-backend": true, "strata-silica/storage-gitops": true, "siren-observer/observability-gitops": true}

type maeEnvelope struct {
	EventID    string `json:"event_id"`
	Repository string `json:"source_repository"`
	Revision   string `json:"source_revision"`
	URL        string `json:"source_url"`
	Title      string `json:"task_title"`
	Context    string `json:"task_context"`
	Task       string `json:"task_ref"`
}
type maeInput struct {
	Action        string      `json:"action"`
	Channel       string      `json:"channelRef"`
	Task          string      `json:"taskRef"`
	ClaimRevision int64       `json:"claimRevision"`
	Envelope      maeEnvelope `json:"envelope"`
}
type maeTask struct {
	Channel       string   `json:"channelRef"`
	Task          string   `json:"taskRef"`
	Kind          string   `json:"sourceKind"`
	Repository    string   `json:"sourceRepo"`
	Number        int64    `json:"sourceNumber"`
	URL           string   `json:"sourceUrl"`
	Title         string   `json:"title"`
	Summary       string   `json:"summary"`
	Priority      string   `json:"priority"`
	Labels        []string `json:"labels"`
	State         string   `json:"state"`
	ClaimedBy     string   `json:"claimedBy"`
	ClaimExpires  string   `json:"claimExpiresAt"`
	ClaimRevision int64    `json:"claimRevision"`
	Updated       string   `json:"sourceUpdatedAt"`
}
type maeManifest struct {
	SchemaVersion int       `json:"schemaVersion"`
	Contract      string    `json:"providerContract"`
	EventID       string    `json:"eventId"`
	EventSHA      string    `json:"eventSHA"`
	EnvelopeSHA   string    `json:"envelopeSHA"`
	BundleSHA     string    `json:"bundleSHA"`
	Repository    string    `json:"sourceRepository"`
	Revision      string    `json:"sourceRevision"`
	Boundary      string    `json:"shallowBoundary"`
	Task          string    `json:"taskRef"`
	ClaimRevision int64     `json:"claimRevision"`
	Authorization string    `json:"authorizationId"`
	Runtime       string    `json:"runtimeUID"`
	User          string    `json:"userId"`
	Provider      string    `json:"providerSandboxId"`
	Custody       string    `json:"custodyRef"`
	Session       string    `json:"sessionId"`
	Generation    string    `json:"runtimeGeneration"`
	Expires       time.Time `json:"expiresAt"`
}
type maeReply struct {
	State         string         `json:"state"`
	EventID       string         `json:"eventId"`
	EventSHA      string         `json:"eventSHA"`
	EnvelopeSHA   string         `json:"envelopeSHA"`
	Revision      string         `json:"sourceRevision"`
	Task          string         `json:"taskRef"`
	ClaimRevision int64          `json:"claimRevision"`
	Authorization string         `json:"authorizationId"`
	Runtime       string         `json:"runtimeUID"`
	Expires       time.Time      `json:"expiresAt"`
	SourceReady   bool           `json:"sourceReady"`
	Receipt       map[string]any `json:"receipt,omitempty"`
	ReportSHA     string         `json:"reportSHA256,omitempty"`
	PatchSHA      string         `json:"patchSHA256,omitempty"`
	Report        string         `json:"reportBase64,omitempty"`
	Patch         string         `json:"patchBase64,omitempty"`
}

func maeValidate(in maeInput, t maeTask, now time.Time) (time.Time, error) {
	expiry, e := time.Parse(time.RFC3339Nano, t.ClaimExpires)
	expected := "codex-" + manHash([]byte(maeAgent + "\x1f" + t.Task + "\x1f" + t.Updated))[:40]
	if e != nil || !expiry.After(now) || expiry.After(now.Add(16*time.Minute)) || !tenantName.MatchString(in.Channel) || !maeTaskRef.MatchString(in.Task) || in.ClaimRevision < 1 || t.Channel != in.Channel || t.Task != in.Task || t.ClaimRevision != in.ClaimRevision || t.ClaimedBy != maeAgent || t.State != "in_progress" || in.Envelope.Task != t.Task || in.Envelope.Repository != t.Repository || !maeOwners[t.Repository] || in.Envelope.URL != t.URL || !maeSHA.MatchString(in.Envelope.Revision) || in.Envelope.EventID != expected || !maeEventID.MatchString(expected) || utf8.RuneCountInString(in.Envelope.Title) > 240 || len(in.Envelope.Context) > 30000 || maeCredentialText.MatchString(in.Envelope.Context) || maeCredentialText.MatchString(in.Envelope.Title) {
		return time.Time{}, manBad
	}
	if in.Action != "submit" && in.Action != "status" && in.Action != "result" {
		return time.Time{}, manBad
	}
	if !regexp.MustCompile(`^https://github\.com/` + regexp.QuoteMeta(t.Repository) + `/issues/[1-9][0-9]*(?:#issuecomment-[0-9]+)?$`).MatchString(t.URL) {
		return time.Time{}, manBad
	}
	return expiry, nil
}
func maeTaskRead(ctx context.Context, in maeInput) (maeTask, error) {
	var empty maeTask
	raw, _ := json.Marshal(map[string]string{"p_agent_ref": maeAgent, "p_channel_ref": in.Channel})
	req, _ := http.NewRequestWithContext(ctx, "POST", "http://supabase-identity-rest-ro.supabase-identity.svc:3000/rpc/agent_bulletin_for_agent", bytes.NewReader(raw))
	req.Header.Set("Authorization", "Bearer "+os.Getenv("MANAGED_ADMIN_AGENT_SERVICE_ROLE_KEY"))
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Content-Profile", "api")
	req.Header.Set("Accept-Profile", "api")
	client := &http.Client{Timeout: 5 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, e := client.Do(req)
	if e != nil {
		return empty, manBad
	}
	defer resp.Body.Close()
	var rows []maeTask
	if resp.StatusCode != 200 || manDecode(resp.Body, 2<<20, &rows) != nil {
		return empty, manBad
	}
	found := false
	for _, t := range rows {
		if t.Task == in.Task {
			if found {
				return empty, manBad
			}
			found = true
			empty = t
		}
	}
	if !found {
		return empty, manBad
	}
	return empty, nil
}
func maeAuthority(ctx context.Context, in maeInput) (managedCustodyMeta, time.Time, error) {
	var none managedCustodyMeta
	t, e := maeTaskRead(ctx, in)
	if e != nil {
		return none, time.Time{}, manBad
	}
	expiry, e := maeValidate(in, t, time.Now())
	if e != nil {
		return none, time.Time{}, manBad
	}
	rows, e := manList(ctx)
	if e != nil {
		return none, time.Time{}, manBad
	}
	found := false
	for _, m := range rows {
		if mamEligible(m) {
			if found {
				return none, time.Time{}, manBad
			}
			none = m
			found = true
		}
	}
	target, lease, e := manLease(none, time.Now())
	if !found || e != nil {
		return none, time.Time{}, manBad
	}
	p, e := manPermit(ctx, none)
	if e != nil || !reflect.DeepEqual(p, none) {
		return none, time.Time{}, manBad
	}
	if _, e = agentCustodyValidateTarget(ctx, target); e != nil || cubeCustodyControl(ctx, target, false) != nil {
		return none, time.Time{}, manBad
	}
	if lease.Before(expiry) {
		expiry = lease
	}
	if in.Action == "submit" {
		cutoff, e := mamDeadline(none, time.Now())
		if e != nil {
			return none, time.Time{}, manBad
		}
		if cutoff.Before(expiry) {
			expiry = cutoff
		}
	}

	return none, expiry, nil
}
func maeManifestMatches(p maeManifest, m managedCustodyMeta, in maeInput, raw []byte, now time.Time) bool {
	return p.SchemaVersion == 1 && p.Contract == maeContract && p.EventID == in.Envelope.EventID && p.EventSHA == manHash([]byte(p.EventID)) && p.EnvelopeSHA == manHash(raw) && manDigest.MatchString(p.BundleSHA) && p.Repository == in.Envelope.Repository && p.Revision == in.Envelope.Revision && p.Boundary == p.Revision && p.Task == in.Task && p.ClaimRevision <= in.ClaimRevision && p.ClaimRevision > 0 && p.Authorization == m.AuthorizationID && p.Runtime == m.RuntimeUID && p.User == m.UserID && p.Provider == m.ProviderSandboxID && p.Custody == m.CustodyRef && p.Generation == m.RuntimeGeneration && p.Session != "" && (in.Action != "submit" || p.Expires.After(now)) && !p.Expires.IsZero() && p.Expires.Before(now.Add(16*time.Minute))
}
func maeGuest(ctx context.Context, base, event, action string) error {
	if !manDigest.MatchString(event) || (action != "submit" && action != "status" && action != "result") {
		return manBad
	}
	return cubeCustodyCommand(ctx, base, "exec /usr/bin/python3 -I -B /opt/agent-town/event_transport.py --action "+action+" --event "+event+" >/dev/null 2>&1")
}
func maePrivateRead(ctx context.Context, base, path string, limit int64) ([]byte, error) {
	req, _ := http.NewRequestWithContext(ctx, "GET", "http://cube-recovery-proxy.cube-trial.svc.cluster.local"+base+"/files?path="+url.QueryEscape(path), nil)
	req.Header.Set("Authorization", "Basic cm9vdDo=")
	req.Header.Set("Connect-Protocol-Version", "1")
	resp, e := agentCustodyHTTP.Do(req)
	if e != nil {
		return nil, manBad
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return nil, agentCustodyHTTPStatus(resp.StatusCode)
	}
	b, e := io.ReadAll(io.LimitReader(resp.Body, limit+1))
	if e != nil || int64(len(b)) > limit {
		return nil, manBad
	}
	return b, nil
}
func (s *server) managedAgentEventHTTP(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	fail := func(code int) { writeJSON(w, code, map[string]string{"error": "managed_agent_event_rejected"}) }
	if os.Getenv("MANAGED_AGENT_EVENT_TRANSPORT") != "enabled" {
		fail(503)
		return
	}
	if r.TLS == nil && r.Header.Get("X-Forwarded-Proto") != "https" {
		fail(401)
		return
	}
	key := os.Getenv("MANAGED_ADMIN_AGENT_SERVICE_ROLE_KEY")
	secret, e := managedCustodyServiceSecret(r.Context())
	if key == "" || e != nil || secret == "" || subtle.ConstantTimeCompare([]byte(key), []byte(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))) != 1 || subtle.ConstantTimeCompare([]byte(secret), []byte(r.Header.Get("X-RE8CH-Custody-Service-Token"))) != 1 {
		fail(401)
		return
	}
	var in maeInput
	r.Body = http.MaxBytesReader(w, r.Body, 48000)
	if manDecode(r.Body, 48000, &in) != nil {
		fail(400)
		return
	}
	if !maeDispatchMu.TryLock() {
		fail(409)
		return
	}
	defer maeDispatchMu.Unlock()
	reply, e := maeExecute(r.Context(), in)
	if e != nil {
		fail(409)
		return
	}
	writeJSON(w, 200, reply)
}
func maeReplyMatches(out maeReply, p maeManifest) bool {
	if out.EventSHA != p.EventSHA || out.EventID != p.EventID || out.EnvelopeSHA != p.EnvelopeSHA || out.Revision != p.Revision || out.Task != p.Task || out.ClaimRevision != p.ClaimRevision || out.Authorization != p.Authorization || out.Runtime != p.Runtime || !out.Expires.Equal(p.Expires) {
		return false
	}
	if out.State != "accepted" && out.State != "running" && out.State != "completed" && out.State != "unknown" && out.State != "blocked" {
		return false
	}
	allowed := map[string]bool{}
	for _, k := range strings.Fields("event_id task_ref source_repository source_revision source_url model official_runtime fingerprint thread_id status turn_status provider_budget_stopped token_usage task_result fixed_checks sandbox_boundary report_sha256 patch_sha256 has_changes publication runtime_acceptance") {
		allowed[k] = true
	}
	for k := range out.Receipt {
		if !allowed[k] {
			return false
		}
	}
	if out.State == "completed" && (!out.SourceReady || out.Receipt["event_id"] != p.EventID || out.Receipt["source_repository"] != p.Repository || out.Receipt["source_revision"] != p.Revision || out.Receipt["task_ref"] != p.Task || out.Receipt["report_sha256"] != out.ReportSHA || out.Receipt["patch_sha256"] != out.PatchSHA) {
		return false
	}
	return true
}
func maeExecute(ctx context.Context, in maeInput) (maeReply, error) {
	var out maeReply
	m, expiry, e := maeAuthority(ctx, in)
	if e != nil {
		return out, manBad
	}
	raw, _ := json.Marshal(in.Envelope)
	event := manHash([]byte(in.Envelope.EventID))
	base := "/sandbox/" + url.PathEscape(m.ProviderSandboxID) + "/49983"
	dir := "/root/.re8ch/events/" + event
	manifestRaw, e := maePrivateRead(ctx, base, dir+"/manifest.json", 16000)
	var p maeManifest
	if e == nil {
		if manDecode(bytes.NewReader(manifestRaw), 16000, &p) != nil || !maeManifestMatches(p, m, in, raw, time.Now()) {
			return out, manBad
		}
	} else {
		var status agentCustodyHTTPStatus
		if !errors.As(e, &status) || status != 404 || in.Action != "submit" {
			return out, manBad
		}
		bundle, e := maeBuildSource(ctx, in.Envelope.Repository, in.Envelope.Revision)
		if e != nil {
			return out, manBad
		}
		defer os.RemoveAll(bundle.dir)
		p = maeManifest{1, maeContract, in.Envelope.EventID, event, manHash(raw), bundle.sha, in.Envelope.Repository, in.Envelope.Revision, in.Envelope.Revision, in.Task, in.ClaimRevision, m.AuthorizationID, m.RuntimeUID, m.UserID, m.ProviderSandboxID, m.CustodyRef, m.SessionID, m.RuntimeGeneration, expiry}
		fresh, _, checkErr := maeAuthority(ctx, in)
		if checkErr != nil || fresh.AuthorizationID != m.AuthorizationID || fresh.RuntimeUID != m.RuntimeUID || fresh.RuntimeGeneration != m.RuntimeGeneration {
			return out, manBad
		}
		if maeUpload(ctx, base, p, raw, bundle.path) != nil {
			return out, manBad
		}
	}
	if maeGuest(ctx, base, event, in.Action) != nil {
		return out, manBad
	}
	b, e := maePrivateRead(ctx, base, dir+"/transport-receipt.json", 64000)
	if e != nil || manDecode(bytes.NewReader(b), 64000, &out) != nil {
		return out, manBad
	}
	if !maeReplyMatches(out, p) {
		return maeReply{}, manBad
	}

	if in.Action == "result" && out.State == "completed" {
		root := "/root/.re8ch/driver/event-checkpoints/" + event
		for _, a := range []struct {
			suffix, hash string
			dst          *string
		}{{".report.md", out.ReportSHA, &out.Report}, {".patch", out.PatchSHA, &out.Patch}} {
			if !manDigest.MatchString(a.hash) {
				return maeReply{}, manBad
			}
			b, e := maePrivateRead(ctx, base, root+a.suffix, 512<<10)
			if e != nil || manHash(b) != a.hash {
				return maeReply{}, manBad
			}
			*a.dst = base64.StdEncoding.EncodeToString(b)
		}
	}
	fresh, _, e := maeAuthority(ctx, in)
	if e != nil || fresh.AuthorizationID != m.AuthorizationID || fresh.RuntimeUID != m.RuntimeUID || fresh.RuntimeGeneration != m.RuntimeGeneration {
		return maeReply{}, manBad
	}
	return out, nil
}
