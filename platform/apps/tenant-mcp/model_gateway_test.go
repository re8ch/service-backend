package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

func modelGatewayFixture(t *testing.T) {
	t.Helper()
	t.Setenv("LITELLM_GATEWAY_URL", "https://gateway.invalid/v1")
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test-control")
	original := modelGatewayCredentialMaterial
	modelGatewayCredentialMaterial = func(_ context.Context, tenant, reference string) (string, map[string]string, error) {
		if tenant != "re8ch" || reference != "credential://litellm/re8ch/0123456789abcdef0123456789abcdef" {
			return "", nil, fmt.Errorf("unexpected credential scope")
		}
		return "litellm", map[string]string{"key": "test-tenant-key"}, nil
	}
	t.Cleanup(func() { modelGatewayCredentialMaterial = original })
}

func modelGatewayServices(tenant, accessRef string, models []any) map[string]any {
	return map[string]any{"items": []any{map[string]any{
		"metadata": map[string]any{"name": "agent-runtime", "generation": float64(1)},
		"spec":     map[string]any{"tenantRef": tenant, "serviceClass": modelGatewayCapability},
		"status":   map[string]any{"phase": "Ready", "observedGeneration": float64(1), "access": map[string]any{"accessRef": accessRef, "models": models}},
	}}}
}

func TestModelGatewayBindingIsolation(t *testing.T) {
	modelGatewayFixture(t)
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, modelGatewayServices("re8ch", "credential://litellm/re8ch/0123456789abcdef0123456789abcdef", []any{"research-model"}))
	}))
	defer control.Close()
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	if !modelGatewayConfigured(context.Background(), "re8ch") {
		t.Fatal("expected configured binding")
	}
	for _, tenant := range []string{"admin", "other", "personal-standard"} {
		if _, err := tenantModelGatewayBindings(context.Background(), tenant); err == nil {
			t.Fatalf("cross-tenant binding accepted: %s", tenant)
		}
	}
}

func TestModelGatewayGrantIsRequiredBeforeCredentials(t *testing.T) {
	modelGatewayFixture(t)
	calls := 0
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		calls++
		if r.Header.Get("X-Tenant-Ref") != "re8ch" {
			t.Error("unexpected caller scope")
		}
		writeJSON(w, 200, map[string]any{"tenantRef": "re8ch", "grants": []any{}})
	}))
	defer control.Close()
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test-control")
	s := &server{}
	for _, id := range []identity{{Subject: "user", Tenant: "re8ch", Role: "operator"}, {Subject: "service", Tenant: "re8ch", Role: "admin", Service: true}} {
		if _, err := s.callModelGateway(context.Background(), id, "model_gateway_catalog", map[string]any{}); err == nil {
			t.Fatal("unauthorized request accepted")
		}
	}
	if calls != 1 {
		t.Fatalf("service token reached grant backend: %d", calls)
	}
}

func TestModelGatewayPayloadRejectsEscapesAndLimits(t *testing.T) {
	binding := modelGatewayBinding{Models: []string{"research-model"}}
	valid := func() map[string]any {
		return map[string]any{"model": "research-model", "messages": []any{map[string]any{"role": "user", "content": "Synthetic task"}}}
	}
	for _, mutate := range []func(map[string]any){
		func(a map[string]any) { a["tenant"] = "other" },
		func(a map[string]any) { a["api_key"] = "override" },
		func(a map[string]any) { a["model"] = "unapproved" },
		func(a map[string]any) { a["max_output_tokens"] = float64(2049) },
		func(a map[string]any) { a["max_output_tokens"] = float64(1.5) },
		func(a map[string]any) { a["messages"] = []any{map[string]any{"role": "tool", "content": "bad"}} },
		func(a map[string]any) {
			a["messages"] = []any{map[string]any{"role": "user", "content": strings.Repeat("x", 32769)}}
		},
		func(a map[string]any) { a["messages"] = []any{} },
	} {
		args := valid()
		mutate(args)
		if _, err := modelGatewayPayload(args, binding); err == nil {
			t.Fatal("invalid payload accepted")
		}
	}
	payload, err := modelGatewayPayload(valid(), binding)
	if err != nil || payload["max_tokens"] != 1200 || payload["stream"] != false || payload["n"] != 1 {
		t.Fatalf("unexpected bounded payload: %v %v", payload, err)
	}
}

func TestModelGatewayTransportDoesNotLeakOrRedirect(t *testing.T) {
	forwarded := 0
	destination := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { forwarded++ }))
	defer destination.Close()
	upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer sensitive-test-key" {
			t.Error("missing tenant authorization")
		}
		if r.URL.Path == "/redirect" {
			http.Redirect(w, r, destination.URL, 302)
			return
		}
		if r.URL.Path == "/large" {
			fmt.Fprint(w, strings.Repeat("x", modelGatewayMaxResponse+1))
			return
		}
		if r.URL.Path == "/slow" {
			time.Sleep(30 * time.Millisecond)
			return
		}
		http.Error(w, "sensitive-test-key upstream debugging", 403)
	}))
	defer upstream.Close()
	client := &modelGatewayClient{base: upstream.URL, token: "sensitive-test-key", http: &http.Client{Timeout: 10 * time.Millisecond, CheckRedirect: func(*http.Request, []*http.Request) error { return fmt.Errorf("redirect denied") }}}
	for _, path := range []string{"/redirect", "/error", "/large", "/slow"} {
		_, err := client.request(context.Background(), "GET", path, nil)
		if err == nil || strings.Contains(err.Error(), "sensitive-test-key") || strings.Contains(err.Error(), upstream.URL) {
			t.Fatalf("unsafe error for %s: %v", path, err)
		}
	}
	if forwarded != 0 {
		t.Fatal("authorization redirected")
	}
}

func TestModelGatewayCompletionRejectsTruncationAndFiltersMetadata(t *testing.T) {
	result := map[string]any{"model": "resolved-model", "choices": []any{map[string]any{"finish_reason": "length", "message": map[string]any{"content": "partial"}}}, "api_key": "must-not-return", "usage": map[string]any{"prompt_tokens": float64(10), "cost": "must-not-return"}}
	if _, err := modelGatewayCompletion(result); err == nil {
		t.Fatal("truncated output accepted")
	}
	object(slice(result["choices"])[0])["finish_reason"] = "stop"
	value, err := modelGatewayCompletion(result)
	if err != nil {
		t.Fatal(err)
	}
	raw, _ := json.Marshal(value)
	if strings.Contains(string(raw), "must-not-return") || value["browserExecuted"] != false || value["model"] != "resolved-model" {
		t.Fatalf("unsafe completion: %s", raw)
	}
}

func TestModelGatewaySDKIntegerArgument(t *testing.T) {
	ctx := context.Background()
	ms := mcp.NewServer(&mcp.Implementation{Name: "test", Version: "1"}, nil)
	definitions, err := legacyDefinitions()
	if err != nil {
		t.Fatal(err)
	}
	definition := definitions["model_gateway_chat"]
	mcp.AddTool(ms, &mcp.Tool{Name: definition.Name, InputSchema: definition.InputSchema}, func(ctx context.Context, req *mcp.CallToolRequest, args map[string]any) (*mcp.CallToolResult, any, error) {
		payload, err := modelGatewayPayload(args, modelGatewayBinding{Models: []string{"research-model"}})
		return nil, payload, err
	})
	left, right := mcp.NewInMemoryTransports()
	ss, err := ms.Connect(ctx, left, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer ss.Close()
	client := mcp.NewClient(&mcp.Implementation{Name: "test", Version: "1"}, nil)
	session, err := client.Connect(ctx, right, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer session.Close()
	result, err := session.CallTool(ctx, &mcp.CallToolParams{Name: "model_gateway_chat", Arguments: map[string]any{"model": "research-model", "messages": []any{map[string]any{"role": "user", "content": "Synthetic task"}}, "max_output_tokens": 512}})
	if err != nil || result.IsError {
		t.Fatalf("SDK integer was rejected: %v %v", result, err)
	}
}

func TestModelGatewayAuthenticatedSDKCallsUseTenantKeyOnce(t *testing.T) {
	modelGatewayFixture(t)
	s := testServer(t)
	posts := 0
	gateway := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer test-tenant-key" {
			t.Error("wrong tenant credential")
		}
		if r.URL.Path == "/v1/models" {
			writeJSON(w, 200, map[string]any{"data": []any{map[string]any{"id": "research-model"}, map[string]any{"id": "not-approved"}}, "private_config": "must-not-return"})
			return
		}
		if r.URL.Path != "/v1/chat/completions" || r.Method != "POST" {
			t.Errorf("unexpected gateway route: %s", r.URL.Path)
		}
		posts++
		var payload map[string]any
		if json.NewDecoder(r.Body).Decode(&payload) != nil || payload["max_tokens"] != float64(512) || payload["stream"] != false {
			t.Error("unbounded SDK payload")
		}
		writeJSON(w, 200, map[string]any{"model": "resolved-model", "choices": []any{map[string]any{"finish_reason": "stop", "message": map[string]any{"role": "assistant", "content": "Synthetic finding"}}}})
	}))
	defer gateway.Close()
	// Trust only this test server's certificate. Production clients still use
	// normal system roots; no TLS verification bypass is added to runtime code.
	oldTransport := http.DefaultTransport
	http.DefaultTransport = gateway.Client().Transport
	defer func() { http.DefaultTransport = oldTransport }()
	t.Setenv("LITELLM_GATEWAY_URL", gateway.URL)
	goTrue := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { writeJSON(w, 200, map[string]string{"id": "user-1"}) }))
	defer goTrue.Close()
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/v1/capabilities" {
			writeJSON(w, 200, map[string]any{"tenantRef": "re8ch", "grants": []any{map[string]any{"consumableRef": modelGatewayCapability, "roleRef": "operator", "lifecycle": "Active"}}})
			return
		}
		if r.URL.Path == "/v1/services" {
			writeJSON(w, 200, modelGatewayServices("re8ch", "credential://litellm/re8ch/0123456789abcdef0123456789abcdef", []any{"research-model"}))
			return
		}
		writeJSON(w, 200, map[string]string{"tenantRef": "re8ch", "role": "operator", "defaultNamespace": "re8ch"})
	}))
	defer control.Close()
	t.Setenv("SUPABASE_USER_URL", goTrue.URL)
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test-control")
	for _, endpoint := range []string{"/mcp", "/self-service/mcp"} {
		for _, params := range []string{`{"name":"model_gateway_catalog","arguments":{}}`, `{"name":"model_gateway_chat","arguments":{"model":"research-model","messages":[{"role":"user","content":"Synthetic task"}],"max_output_tokens":512}}`} {
			req := httptest.NewRequest("POST", endpoint, strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":`+params+`}`))
			req.Header.Set("Authorization", "Bearer "+fixtureToken())
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set("Accept", "application/json, text/event-stream")
			recorder := httptest.NewRecorder()
			s.handler().ServeHTTP(recorder, req)
			body := recorder.Body.String()
			if recorder.Code != 200 || strings.Contains(body, `"isError":true`) || strings.Contains(body, "must-not-return") || strings.Contains(body, "not-approved") || strings.Contains(body, "test-tenant-key") {
				t.Fatalf("unsafe SDK result: %d %s", recorder.Code, body)
			}
			if !strings.Contains(body, "research-model") && !strings.Contains(body, "Synthetic finding") {
				t.Fatalf("missing completion/catalog: %s", body)
			}
		}
	}
	testCatalogModels(t, s)
	if posts != 3 {
		t.Fatalf("expected one POST per call, got %d", posts)
	}
}

func TestModelGatewayUpstreamFailuresHTTPToMCP(t *testing.T) {
	for _, status := range []int{402, 404, 429, 500} {
		t.Run(fmt.Sprint(status), func(t *testing.T) {
			modelGatewayFixture(t)
			s := testServer(t)
			posts := 0
			gateway := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.Header.Get("Authorization") != "Bearer test-tenant-key" {
					t.Error("wrong tenant credential")
				}
				if r.URL.Path == "/v1/models" {
					writeJSON(w, 200, map[string]any{"data": []any{map[string]any{"id": "research-model"}, map[string]any{"id": "not-approved"}}, "private_config": "must-not-return"})
					return
				}
				if r.URL.Path != "/v1/chat/completions" || r.Method != "POST" {
					t.Errorf("unexpected gateway route: %s", r.URL.Path)
				}
				posts++
				var payload map[string]any
				if json.NewDecoder(r.Body).Decode(&payload) != nil || payload["max_tokens"] != float64(512) || payload["stream"] != false {
					t.Error("unbounded SDK payload")
				}
				w.WriteHeader(status)
				_, _ = w.Write([]byte(`{"api_key":"must-not-return","prompt":"must-not-return"}`))
			}))
			defer gateway.Close()
			// Trust only this test server's certificate. Production clients still use
			// normal system roots; no TLS verification bypass is added to runtime code.
			oldTransport := http.DefaultTransport
			http.DefaultTransport = gateway.Client().Transport
			defer func() { http.DefaultTransport = oldTransport }()
			t.Setenv("LITELLM_GATEWAY_URL", gateway.URL)
			goTrue := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { writeJSON(w, 200, map[string]string{"id": "user-1"}) }))
			defer goTrue.Close()
			control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				if r.URL.Path == "/v1/capabilities" {
					writeJSON(w, 200, map[string]any{"tenantRef": "re8ch", "grants": []any{map[string]any{"consumableRef": modelGatewayCapability, "roleRef": "operator", "lifecycle": "Active"}}})
					return
				}
				if r.URL.Path == "/v1/services" {
					writeJSON(w, 200, modelGatewayServices("re8ch", "credential://litellm/re8ch/0123456789abcdef0123456789abcdef", []any{"research-model"}))
					return
				}
				writeJSON(w, 200, map[string]string{"tenantRef": "re8ch", "role": "operator", "defaultNamespace": "re8ch"})
			}))
			defer control.Close()
			t.Setenv("SUPABASE_USER_URL", goTrue.URL)
			t.Setenv("TENANT_CONTROL_URL", control.URL)
			t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test-control")
			req := httptest.NewRequest("POST", "/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"model_gateway_chat","arguments":{"model":"research-model","messages":[{"role":"user","content":"private-prompt"}],"max_output_tokens":512}}}`))
			req.Header.Set("Authorization", "Bearer "+fixtureToken())
			req.Header.Set("Content-Type", "application/json")
			req.Header.Set("Accept", "application/json, text/event-stream")
			recorder := httptest.NewRecorder()
			s.handler().ServeHTTP(recorder, req)
			body := recorder.Body.String()
			for _, secret := range []string{"must-not-return", "test-tenant-key", "private-prompt", "INVALID_ARGUMENT"} {
				if strings.Contains(body, secret) {
					t.Fatalf("unsafe result: %s", body)
				}
			}
			var envelope struct {
				Result struct {
					IsError    bool `json:"isError"`
					Structured struct {
						Error modelGatewayFailure `json:"error"`
					} `json:"structuredContent"`
				} `json:"result"`
			}
			if err := json.Unmarshal(recorder.Body.Bytes(), &envelope); err != nil {
				t.Fatalf("invalid response: %s", body)
			}
			f := envelope.Result.Structured.Error
			if recorder.Code != 200 || !envelope.Result.IsError || f.Status != status || f.Category != "upstream_http" || f.Outcome != "upstream_error" || f.Stage != "model_gateway.upstream" || f.RetrySafe || !f.QuotaMaybeConsumed || !strings.HasPrefix(f.OperationID, "op_") {
				t.Fatalf("lost typed failure: %s", body)
			}
			if posts != 1 {
				t.Fatalf("retried upstream: %d", posts)
			}
		})
	}
}

func TestModelGatewayTimeoutAndInvalidResponseRemainUnknown(t *testing.T) {
	for _, mode := range []string{"timeout", "json", "large", "truncated"} {
		t.Run(mode, func(t *testing.T) {
			var calls atomic.Int32
			upstream := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				calls.Add(1)
				if mode == "timeout" {
					time.Sleep(60 * time.Millisecond)
					return
				}
				if mode == "json" {
					_, _ = w.Write([]byte("private-invalid-json"))
					return
				}
				if mode == "large" {
					_, _ = w.Write([]byte(strings.Repeat("s", modelGatewayMaxResponse+1)))
					return
				}
				w.Header().Set("Content-Length", "1000")
				_, _ = w.Write([]byte("short"))
			}))
			defer upstream.Close()
			client := &modelGatewayClient{base: upstream.URL, token: "private-key", http: &http.Client{Timeout: 20 * time.Millisecond}}
			_, err := client.request(context.Background(), http.MethodPost, "/chat/completions", map[string]any{"prompt": "private-prompt"})
			result := modelGatewayFailureResult(err)
			if result == nil || !result.IsError {
				t.Fatalf("missing typed unknown: %v", err)
			}
			raw, _ := json.Marshal(result)
			for _, secret := range []string{"private-key", "private-prompt", "private-invalid-json"} {
				if strings.Contains(string(raw), secret) {
					t.Fatal("leaked provider content")
				}
			}
			var failure *modelGatewayFailure
			if !errors.As(err, &failure) || failure.Outcome != "unknown" || failure.RetrySafe || !failure.QuotaMaybeConsumed || failure.OperationID == "" {
				t.Fatalf("unsafe unknown: %s", raw)
			}
			if mode == "timeout" && failure.Category != "upstream_timeout" {
				t.Fatalf("timeout classification: %s", raw)
			}
			if calls.Load() != 1 {
				t.Fatalf("retried uncertain request: %d", calls.Load())
			}
		})
	}
}
func TestModelGatewayCallerErrorsAreNotUpstreamFailures(t *testing.T) {
	_, err := modelGatewayPayload(map[string]any{"model": "outside"}, modelGatewayBinding{Models: []string{"allowed"}})
	if err == nil || modelGatewayFailureResult(err) != nil {
		t.Fatal("caller argument error became upstream failure")
	}
}

func TestModelGatewaySafeProviderErrorEvidence(t *testing.T) {
	for _, tc := range []struct {
		name, body, id string
		want           bool
	}{
		{"known", `{"error":{"code":"model_not_found","type":"invalid_request_error","param":"model","message":"private-message","api_key":"private-key"}}`, "req_0123456789abcdef", true},
		{"unknown", `{"error":{"code":"private-key","type":"private-prompt","param":"private-message"}}`, "private-key", false},
		{"oversized", strings.Repeat("x", 8193), "", false},
		{"malformed", `{"error":"private-message"}`, "", false},
	} {
		t.Run(tc.name, func(t *testing.T) {
			f := gatewayFailure(context.Background(), 404, "upstream_http", "upstream_error", true)
			r := &http.Response{Header: http.Header{}, Body: io.NopCloser(strings.NewReader(tc.body))}
			r.Header.Set("X-Request-ID", tc.id)
			readModelGatewayError(r, f)
			if tc.want {
				if f.ProviderCode != "model_not_found" || f.ProviderType != "invalid_request_error" || f.ProviderParameter != "model" || f.UpstreamRequestID != tc.id {
					t.Fatalf("lost finite evidence: %+v", f)
				}
			} else if f.ProviderCode != "" || f.ProviderType != "" || f.ProviderParameter != "" || f.UpstreamRequestID != "" {
				t.Fatalf("unreviewed evidence accepted: %+v", f)
			}
			raw, _ := json.Marshal(f)
			for _, secret := range []string{"private-message", "private-key", "private-prompt"} {
				if strings.Contains(string(raw), secret) {
					t.Fatal("private upstream error escaped")
				}
			}
		})
	}
}

func TestModelGatewaySelectsOnlyUniqueTenantBinding(t *testing.T) {
	modelGatewayFixture(t)
	const a = "credential://litellm/re8ch/0123456789abcdef0123456789abcdef"
	const b = "credential://litellm/re8ch/1123456789abcdef0123456789abcdef"
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/v1/capabilities" {
			writeJSON(w, 200, map[string]any{"tenantRef": "re8ch", "grants": []any{map[string]any{"consumableRef": modelGatewayCapability, "roleRef": "operator", "lifecycle": "Active"}}})
			return
		}
		var items []any
		for _, spec := range []struct{ tenant, ref, model string }{{"re8ch", b, "auto"}, {"re8ch", a, "legacy"}, {"other", a, "legacy"}} {
			items = append(items, slice(modelGatewayServices(spec.tenant, spec.ref, []any{spec.model, "overlap", "hidden-" + spec.model})["items"])...)
		}
		stale := slice(modelGatewayServices("re8ch", a, []any{"auto"})["items"])[0]
		object(object(stale)["status"])["observedGeneration"] = float64(0)
		writeJSON(w, 200, map[string]any{"items": append(items, stale)})
	}))
	defer control.Close()
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	lookups := 0
	modelGatewayCredentialMaterial = func(_ context.Context, tenant, ref string) (string, map[string]string, error) {
		lookups++
		if tenant != "re8ch" || (ref != a && ref != b) {
			return "", nil, errors.New("unexpected key")
		}
		return "litellm", map[string]string{"key": map[string]string{a: "legacy", b: "auto"}[ref]}, nil
	}
	gateway := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		model := strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer ")
		if r.URL.Path == "/v1/models" {
			other := map[string]string{"legacy": "auto", "auto": "legacy"}[model]
			writeJSON(w, 200, map[string]any{"data": []any{map[string]any{"id": model}, map[string]any{"id": "hidden-" + other}, map[string]any{"id": "overlap"}}})
			return
		}
		var payload map[string]any
		if json.NewDecoder(r.Body).Decode(&payload) != nil || payload["model"] != model {
			t.Error("wrong model credential")
		}
		writeJSON(w, 200, map[string]any{"model": model, "choices": []any{map[string]any{"finish_reason": "stop", "message": map[string]any{"role": "assistant", "content": "ok"}}}})
	}))
	defer gateway.Close()
	old := http.DefaultTransport
	http.DefaultTransport = gateway.Client().Transport
	defer func() { http.DefaultTransport = old }()
	t.Setenv("LITELLM_GATEWAY_URL", gateway.URL)
	s := &server{}
	id := identity{Subject: "member", Tenant: "re8ch", Role: "operator"}
	for _, model := range []string{"overlap", "unknown", "legacy", "auto"} {
		before := lookups
		_, err := s.callModelGateway(context.Background(), id, "model_gateway_chat", map[string]any{"model": model, "messages": []any{map[string]any{"role": "user", "content": "hello"}}})
		if model == "overlap" || model == "unknown" {
			if err == nil || lookups != before {
				t.Fatalf("unsafe resolution: %s", model)
			}
		} else if err != nil || lookups != before+1 {
			t.Fatalf("%s %v", model, err)
		}
	}
	result, err := s.callModelGateway(context.Background(), id, "model_gateway_catalog", nil)
	if err != nil || fmt.Sprint(object(result)["models"]) != "[auto legacy]" {
		t.Fatalf("bad intersection: %v %v", result, err)
	}
}
