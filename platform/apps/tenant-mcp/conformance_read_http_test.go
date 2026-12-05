package main

import (
	"bytes"
	"encoding/json"
	"github.com/google/uuid"
	"io"
	"net/http"
	"net/http/httptest"
	"net/url"
	"strings"
	"sync"
	"testing"
)

type conformanceRewrite struct{ to *url.URL }

func (t conformanceRewrite) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.Scheme+"://"+r.URL.Host != conformanceRuntimeOrigin {
		panic("unexpected runtime origin")
	}
	q := r.Clone(r.Context())
	u := *r.URL
	u.Scheme = t.to.Scheme
	u.Host = t.to.Host
	q.URL = &u
	return http.DefaultTransport.RoundTrip(q)
}

type conformanceHTTPFixture struct {
	s                                        *server
	journal                                  operationJournal
	main, provider                           *httptest.Server
	input                                    conformanceReadInput
	token                                    string
	mu                                       sync.Mutex
	tenant, role, mode                       string
	creates, effects, authCalls, targetCalls int
	runs                                     map[string]map[string]any
	target                                   map[string]any
}

func conformanceTargetFixture() map[string]any {
	return map[string]any{"apiVersion": "conformance.re8ch.com/v1alpha1", "kind": "APIConformanceTarget", "metadata": map[string]any{"name": conformanceReadTarget, "namespace": "api-conformance-system", "uid": "11111111-1111-4111-8111-111111111111", "resourceVersion": "7", "generation": int64(2)}, "spec": map[string]any{"serviceRef": "identity.re8ch.v2", "repository": "re8ch/cloud-functions", "branch": "master", "commit": conformanceReadCommit, "imageDigest": conformanceReadImage, "suspend": false, "baseUrl": "https://api.re8ch.com/auth", "schema": map[string]any{"url": "https://api.re8ch.com/auth/v2/openapi.yaml", "sha256": conformanceReadSchema}, "github": map[string]any{"installationId": "171153917"}, "operations": map[string]any{"allowGeneratedMutations": false, "readOperationIds": []string{"listUsers", "listOrganizations"}, "mutationOperationIds": []string{}}, "limits": map[string]any{"maxExamples": 3, "maxRequests": 200, "ratePerSecond": 1, "timeoutSeconds": 240}, "network": map[string]any{"allowedHosts": []string{"api.re8ch.com"}}, "schedule": map[string]any{"readSeconds": 21600, "mutationSeconds": 86400}}}
}
func (f *conformanceHTTPFixture) set(tenant, role, mode string) {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.tenant = tenant
	f.role = role
	f.mode = mode
}
func (f *conformanceHTTPFixture) counts() (int, int, int) {
	f.mu.Lock()
	defer f.mu.Unlock()
	return f.creates, f.effects, f.authCalls
}
func conformanceHTTP(t *testing.T) *conformanceHTTPFixture {
	t.Helper()
	j, _ := conformancePG(t)
	f := &conformanceHTTPFixture{journal: j, tenant: "admin", role: "admin", token: fixtureToken(), runs: map[string]map[string]any{}, target: conformanceTargetFixture()}
	f.s = &server{ledger: runtimePostgres(j.db)}
	f.input = conformanceReadInput{IdempotencyKey: "http-fixed-key"}
	authority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		f.mu.Lock()
		defer f.mu.Unlock()
		f.authCalls++
		switch r.URL.Path {
		case "/user":
			writeJSON(w, 200, map[string]string{"id": "user-1"})
		case "/v1/resolve-supabase":
			writeJSON(w, 200, map[string]string{"tenantRef": f.tenant, "role": f.role, "defaultNamespace": "admin-default"})
		case "/membership":
			writeJSON(w, 200, []map[string]string{{"tenant_ref": "admin", "tenant_role": "admin"}})
		default:
			w.WriteHeader(404)
		}
	}))
	t.Cleanup(authority.Close)
	t.Setenv("SUPABASE_USER_URL", authority.URL+"/user")
	t.Setenv("TENANT_CONTROL_URL", authority.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "local-fixture-claim-only")
	t.Setenv("PLATFORM_MEMBERSHIP_URL", authority.URL+"/membership")
	t.Setenv("CONFORMANCE_READ_INTAKE_ENABLED", "true")
	mux := http.NewServeMux()
	mux.HandleFunc("POST /platform/conformance/read-requests", f.s.conformanceReadHTTP)
	mux.HandleFunc("GET /internal/conformance-read/authorize", f.s.conformanceReadHTTP)
	mux.HandleFunc("GET /internal/conformance-read/{operationID}", f.s.conformanceReadHTTP)
	mux.HandleFunc("POST /internal/conformance-read/{operationID}/dispatch-consume", f.s.conformanceReadHTTP)
	f.main = httptest.NewServer(mux)
	t.Cleanup(f.main.Close)
	f.provider = httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var in map[string]string
		if json.NewDecoder(r.Body).Decode(&in) != nil {
			w.WriteHeader(400)
			return
		}
		op := in["operationId"]
		path := "/internal/conformance-read/" + op
		if in["action"] == "target" && op == "" {
			path = "/internal/conformance-read/authorize"
		}
		method := "GET"
		var body io.Reader
		if in["action"] == "effect" {
			path += "/dispatch-consume"
			method = "POST"
			body = strings.NewReader("{}")
		}
		req, _ := http.NewRequest(method, f.main.URL+path, body)
		req.Header.Set("Authorization", r.Header.Get("Authorization"))
		resp, err := http.DefaultClient.Do(req)
		if err != nil {
			w.WriteHeader(503)
			return
		}
		defer resp.Body.Close()
		var grant map[string]any
		json.NewDecoder(resp.Body).Decode(&grant)
		if resp.StatusCode != 200 {
			w.WriteHeader(resp.StatusCode)
			return
		}
		f.mu.Lock()
		defer f.mu.Unlock()
		switch in["action"] {
		case "target":
			f.targetCalls++
			if f.mode == "drift-before-dispatch" && f.targetCalls > 1 {
				object(f.target["metadata"])["uid"] = uuid.NewString()
			}
			if f.mode == "status-before-dispatch" && f.targetCalls > 1 {
				object(f.target["metadata"])["resourceVersion"] = "8"
			}
			writeJSON(w, 200, map[string]any{"target": f.target})
		case "effect":
			f.effects++
			if grant["mode"] == "Execute" && f.mode != "absent-unknown" && f.mode != "spoof-success" {
				run := object(grant["run"])
				object(run["metadata"])["uid"] = uuid.NewString()
				object(run["metadata"])["resourceVersion"] = "8"
				f.runs[op] = run
				f.creates++
			}
			if f.mode == "lost-after-create" || f.mode == "absent-unknown" {
				w.WriteHeader(503)
				return
			}
			writeJSON(w, 200, map[string]any{"success": true, "observedRunUID": "untrusted-result-is-ignored"})
		case "observe":
			writeJSON(w, 200, map[string]any{"run": f.runs[op]})
		default:
			w.WriteHeader(400)
		}
	}))
	t.Cleanup(f.provider.Close)
	target, _ := url.Parse(f.provider.URL)
	old := conformanceReadClient
	conformanceReadClient = &http.Client{Transport: conformanceRewrite{target}}
	t.Cleanup(func() { conformanceReadClient = old })
	return f
}
func (f *conformanceHTTPFixture) call(t *testing.T, path, token string, in any) (int, map[string]any) {
	t.Helper()
	raw, _ := json.Marshal(in)
	req, _ := http.NewRequest("POST", f.main.URL+path, bytes.NewReader(raw))
	if token != "" {
		req.Header.Set("Authorization", "Bearer "+token)
	}
	resp, err := http.DefaultClient.Do(req)
	if err != nil {
		t.Fatal(err)
	}
	defer resp.Body.Close()
	var out map[string]any
	json.NewDecoder(resp.Body).Decode(&out)
	return resp.StatusCode, out
}
func TestConformanceRealHTTPAuthorityAndReplay(t *testing.T) {
	f := conformanceHTTP(t)
	if status, _ := f.call(t, "/platform/conformance/read-requests", "", f.input); status != 401 {
		t.Fatal(status)
	}
	for _, tenant := range []string{"re8ch", "personal-example"} {
		f.set(tenant, "admin", "")
		if status, _ := f.call(t, "/platform/conformance/read-requests", f.token, f.input); status != 403 {
			t.Fatal(status)
		}
	}
	f.set("admin", "viewer", "")
	if status, _ := f.call(t, "/platform/conformance/read-requests", f.token, f.input); status != 403 {
		t.Fatal(status)
	}
	f.set("admin", "admin", "")
	status, out := f.call(t, "/platform/conformance/read-requests", f.token, f.input)
	if status != 200 || object(out["operation"])["state"] != "Succeeded" || out["businessVerified"] != false {
		t.Fatal(status, out)
	}
	if asString(object(out["operation"]), "acceptedRunUID") == "" || asString(object(out["operation"]), "acceptedRunRef") == "" {
		t.Fatal("fresh provider UID/ref was not retained")
	}
	op := object(out["operation"])["operationId"]
	_, _, before := f.counts()
	status, replay := f.call(t, "/platform/conformance/read-requests", f.token, f.input)
	creates, _, after := f.counts()
	if status != 200 || object(replay["operation"])["operationId"] != op || replay["replay"] != true || creates != 1 || after <= before {
		t.Fatal("receipt or reauthorisation changed", status, replay)
	}
	f.set("admin", "viewer", "")
	if status, _ = f.call(t, "/platform/conformance/read-requests", f.token, f.input); status != 403 {
		t.Fatal("replay bypassed live authorisation", status)
	}
}
func TestConformanceRealHTTPRejectsCallerOutcomesAndDefaultClosed(t *testing.T) {
	f := conformanceHTTP(t)
	for _, field := range []string{"tenant", "mode", "status", "result", "runUID", "success"} {
		raw, _ := json.Marshal(f.input)
		var body map[string]any
		json.Unmarshal(raw, &body)
		body[field] = "untrusted"
		if status, _ := f.call(t, "/platform/conformance/read-requests", f.token, body); status != 400 {
			t.Fatal(field, status)
		}
	}
	invalid := f.input
	invalid.IdempotencyKey = "short"
	if status, _ := f.call(t, "/platform/conformance/read-requests", f.token, invalid); status != 400 {
		t.Fatal(status)
	}
	t.Setenv("CONFORMANCE_READ_INTAKE_ENABLED", "false")
	if status, _ := f.call(t, "/platform/conformance/read-requests", f.token, f.input); status != 503 {
		t.Fatal(status)
	}
	if journalCount(t, f.journal.db, "operations", "admin") != 0 {
		t.Fatal("invalid request persisted")
	}
}
func TestConformanceRealHTTPFreshGETAndUnknownNeverRecreates(t *testing.T) {
	for _, mode := range []string{"lost-after-create", "absent-unknown", "spoof-success"} {
		t.Run(mode, func(t *testing.T) {
			f := conformanceHTTP(t)
			f.set("admin", "admin", mode)
			status, out := f.call(t, "/platform/conformance/read-requests", f.token, f.input)
			if status != 200 {
				t.Fatal(status, out)
			}
			state := object(out["operation"])["state"]
			creates, _, _ := f.counts()
			if mode == "lost-after-create" {
				if state != "Succeeded" || creates != 1 {
					t.Fatal("fresh GET did not recover Run", out)
				}
			} else if state != "ReconciliationRequired" || creates != 0 {
				t.Fatal("caller response completed journal", out)
			}
			_, out = f.call(t, "/platform/conformance/read-requests", f.token, f.input)
			_, effects, _ := f.counts()
			if effects != 1 {
				t.Fatal("unknown replayed effect", effects)
			}
			if mode != "lost-after-create" && object(out["operation"])["state"] != "ReconciliationRequired" {
				t.Fatal(out)
			}
		})
	}
}
func TestConformanceRealHTTPPreconditionFailureNoDispatch(t *testing.T) {
	f := conformanceHTTP(t)
	f.set("admin", "admin", "drift-before-dispatch")
	status, out := f.call(t, "/platform/conformance/read-requests", f.token, f.input)
	creates, effects, _ := f.counts()
	if status != 200 || object(out["operation"])["state"] != "Failed" || effects != 0 || creates != 0 {
		t.Fatal(status, out)
	}
}

func TestConformanceRealHTTPStatusRVDoesNotChangeIdempotencyAndOriginalSnapshotWins(t *testing.T) {
	f := conformanceHTTP(t)
	f.set("admin", "admin", "status-before-dispatch")
	status, out := f.call(t, "/platform/conformance/read-requests", f.token, f.input)
	if status != 200 || object(out["operation"])["state"] != "Succeeded" {
		t.Fatal(status, out)
	}
	original := object(out["operation"])
	for _, change := range []func(){func() { object(f.target["metadata"])["resourceVersion"] = "9" }, func() {
		object(f.target["metadata"])["generation"] = int64(3)
		object(f.target["spec"])["limits"] = map[string]any{"maxRequests": 201}
	}, func() { object(f.target["metadata"])["uid"] = uuid.NewString() }} {
		f.mu.Lock()
		change()
		f.mu.Unlock()
		status, replay := f.call(t, "/platform/conformance/read-requests", f.token, f.input)
		a, _ := canonicalJSON(original)
		b, _ := canonicalJSON(replay["operation"])
		creates, effects, _ := f.counts()
		if status != 200 || string(a) != string(b) || creates != 1 || effects != 1 {
			t.Fatal("replay resampled status or material intent", status, replay)
		}
	}
	var observation, raw string
	if err := f.journal.db.QueryRow(`SELECT admission_resource_version FROM tenant_runtime.operations WHERE operation_id=$1`, original["operationId"]).Scan(&observation); err != nil || observation != "7" {
		t.Fatal("initial RV history changed", observation, err)
	}
	if err := f.journal.db.QueryRow(`SELECT command_json::text FROM tenant_runtime.operation_intents WHERE operation_id=$1`, original["operationId"]).Scan(&raw); err != nil || strings.Contains(raw, "resourceVersion") {
		t.Fatal("RV entered material command", raw, err)
	}
}
