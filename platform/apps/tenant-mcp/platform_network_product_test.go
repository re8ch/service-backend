package main

import (
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"
)

func networkFrontdoorFixture(t *testing.T, upstream, providerCredential string) func(string, string, string, any) map[string]any {
	t.Helper()
	s := testServer(t)
	goTrue := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		claims, _ := decodeClaims(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
		writeJSON(w, 200, map[string]string{"id": claims.Subject})
	}))
	t.Cleanup(goTrue.Close)
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writeJSON(w, 200, map[string]any{"tenantRef": "admin", "role": "admin", "defaultNamespace": "admin-default", "nativeAccess": true, "hostingMode": "platform-managed"})
	}))
	t.Cleanup(control.Close)
	membership := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		claims, _ := decodeClaims(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
		if claims.Subject == "admin-user" {
			writeJSON(w, 200, []map[string]string{{"tenant_ref": "admin", "tenant_role": "admin"}})
		} else {
			writeJSON(w, 200, []map[string]string{})
		}
	}))
	t.Cleanup(membership.Close)
	t.Setenv("SUPABASE_USER_URL", goTrue.URL)
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "local-claim-fixture")
	t.Setenv("PLATFORM_MEMBERSHIP_URL", membership.URL)
	t.Setenv("SERVICE_API_TOKEN", providerCredential)
	original := platformBackends["native"]
	platformBackends["native"] = platformBackend{URL: upstream, Namespace: "tenant-infrastructure", Secret: "admin-vmcp-backend-auth", SecretKey: "token", Header: "Authorization"}
	t.Cleanup(func() {
		platformBackends["native"] = original
		if s.modules != nil {
			s.modules.close()
		}
	})
	return func(path, subject, method string, params any) map[string]any {
		claims, _ := json.Marshal(map[string]any{"iss": supabaseIssuer, "aud": "authenticated", "sub": subject, "session_id": "network-fixture-" + subject, "exp": time.Now().Add(time.Hour).Unix()})
		token := "eyJhbGciOiJub25lIn0." + base64.RawURLEncoding.EncodeToString(claims) + ".signature"
		if subject == "service" {
			token = providerCredential
		}
		body, _ := json.Marshal(map[string]any{"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
		req := httptest.NewRequest("POST", path, strings.NewReader(string(body)))
		req.Header.Set("Authorization", "Bearer "+token)
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Accept", "application/json, text/event-stream")
		response := httptest.NewRecorder()
		s.handler().ServeHTTP(response, req)
		if response.Code != 200 {
			t.Fatalf("frontdoor HTTP status %d", response.Code)
		}
		var value map[string]any
		if err := json.Unmarshal(response.Body.Bytes(), &value); err != nil {
			t.Fatal(err)
		}
		return value
	}
}
func networkReplyFailed(value map[string]any) bool {
	if value["error"] != nil {
		return true
	}
	r, _ := value["result"].(map[string]any)
	return r["isError"] == true
}
func networkToolListed(value map[string]any, name string) bool {
	r, _ := value["result"].(map[string]any)
	tools, _ := r["tools"].([]any)
	for _, tool := range tools {
		if tool.(map[string]any)["name"] == name {
			return true
		}
	}
	return false
}

func TestNetworkProductFrontdoorIsFixedAuthenticatedAndPublished(t *testing.T) {
	credential := "synthetic-provider-credential"
	listCalls, deliveryCalls := 0, 0
	description := "current definition"
	var forwarded map[string]any
	backend := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer "+credential {
			w.WriteHeader(401)
			return
		}
		var req struct {
			ID     any            `json:"id"`
			Method string         `json:"method"`
			Params map[string]any `json:"params"`
		}
		if err := json.NewDecoder(r.Body).Decode(&req); err != nil {
			t.Error(err)
			return
		}
		if req.ID == nil {
			w.WriteHeader(202)
			return
		}
		reply := map[string]any{"jsonrpc": "2.0", "id": req.ID}
		switch req.Method {
		case "initialize":
			reply["result"] = map[string]any{"protocolVersion": "2025-06-18", "capabilities": map[string]any{"tools": map[string]any{}}, "serverInfo": map[string]string{"name": "native-fixture", "version": "1"}}
		case "tools/list":
			listCalls++
			reply["result"] = map[string]any{"tools": []any{map[string]any{"name": networkProductNativeTool, "description": description, "inputSchema": map[string]any{"type": "object"}}, map[string]any{"name": "unrelated-private-tool", "inputSchema": map[string]any{"type": "object"}}}}
		case "tools/call":
			deliveryCalls++
			if req.Params["name"] != networkProductNativeTool {
				t.Error("arbitrary native tool forwarded")
			}
			forwarded = req.Params["arguments"].(map[string]any)
			reply["error"] = map[string]any{"code": -32000, "message": "binding not configured", "data": map[string]any{"code": "NETWORK_PRODUCT_UNCONFIGURED", "retryable": false, "credential": "must-not-be-returned"}}
		default:
			reply["error"] = map[string]any{"code": -32601, "message": "Method not found"}
		}
		writeJSON(w, 200, reply)
	}))
	defer backend.Close()
	call := networkFrontdoorFixture(t, backend.URL, credential)
	for _, route := range []string{"/mcp", "/plugin/mcp"} {
		list := call(route, "admin-user", "tools/list", map[string]any{})
		if !networkToolListed(list, "platform_network_product_delivery") || !networkToolListed(list, "platform_network_product_capabilities") {
			t.Fatal("reviewed alias not published")
		}
		for _, subject := range []string{"ordinary-user", "service"} {
			before := deliveryCalls
			denied := call(route, subject, "tools/call", map[string]any{"name": "platform_network_product_delivery", "arguments": map[string]any{"installationRef": "probe", "phase": "plan"}})
			if !networkReplyFailed(denied) || deliveryCalls != before {
				t.Fatal("non-human-Admin reached native backend")
			}
		}
		first := call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_capabilities", "arguments": map[string]any{}})
		description += " updated"
		second := call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_capabilities", "arguments": map[string]any{}})
		a, _ := json.Marshal(first)
		b, _ := json.Marshal(second)
		if networkReplyFailed(first) || networkReplyFailed(second) || string(a) == string(b) || strings.Contains(string(b), "unrelated-private-tool") {
			t.Fatal("discovery stale or overbroad")
		}
		before := deliveryCalls
		bad := call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_delivery", "arguments": map[string]any{"installationRef": "probe", "phase": "reconcile"}})
		if !networkReplyFailed(bad) || deliveryCalls != before {
			t.Fatal("unapproved reconciliation forwarded")
		}
		result := call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_delivery", "arguments": map[string]any{"installationRef": "probe", "phase": "plan"}})
		encoded, _ := json.Marshal(result)
		if !networkReplyFailed(result) || !strings.Contains(string(encoded), "NETWORK_PRODUCT_UNCONFIGURED") || strings.Contains(string(encoded), "must-not-be-returned") || strings.Contains(string(encoded), credential) {
			t.Fatal("typed upstream result lost or credential exposed")
		}
		if len(forwarded) != 2 || forwarded["installationRef"] != "probe" || forwarded["phase"] != "plan" {
			t.Fatal("caller arguments replaced")
		}
		ref := "aa967024-33e2-4b85-a580-c797a5796085"
		call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_delivery", "arguments": map[string]any{"installationRef": "probe", "phase": "start", "requestID": ref, "expectedDigest": strings.Repeat("a", 64), "approve": true}})
		if forwarded["requestID"] != ref || forwarded["phase"] != "start" || len(forwarded) != 5 {
			t.Fatal("short native submission lost caller idempotency binding")
		}
		call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_delivery", "arguments": map[string]any{"installationRef": "probe", "phase": "status", "jobRef": ref}})
		if forwarded["jobRef"] != ref || forwarded["phase"] != "status" || len(forwarded) != 3 {
			t.Fatal("readonly status gained execution arguments")
		}
		extra := call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_delivery", "arguments": map[string]any{"installationRef": "probe", "phase": "plan", "url": "https://forbidden.invalid"}})
		if !networkReplyFailed(extra) {
			t.Fatal("arbitrary URL accepted")
		}
	}
	if listCalls != 4 || deliveryCalls != 6 {
		t.Fatalf("unexpected explicit native calls lists=%d deliveries=%d", listCalls, deliveryCalls)
	}
}

// Optional QA exercises the real native HTTP server; identity services remain explicit local fixtures.
func TestNetworkProductFrontdoorRealNative(t *testing.T) {
	endpoint := os.Getenv("RE8CH_NETWORK_NATIVE_QA_URL")
	if endpoint == "" {
		t.Skip("real native QA endpoint not supplied")
	}
	if !strings.HasPrefix(endpoint, "http://127.0.0.1:") {
		t.Fatal("QA endpoint must be loopback")
	}
	credential := os.Getenv("SERVICE_API_TOKEN")
	if credential == "" {
		t.Fatal("QA provider credential absent")
	}
	call := networkFrontdoorFixture(t, endpoint, credential)
	for _, route := range []string{"/mcp", "/plugin/mcp"} {
		caps := call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_capabilities", "arguments": map[string]any{}})
		raw, _ := json.Marshal(caps)
		if networkReplyFailed(caps) || !strings.Contains(string(raw), `"authenticatedBackend":true`) || !strings.Contains(string(raw), `"available":true`) {
			t.Fatalf("native discovery failed: %s", raw)
		}
		result := call(route, "admin-user", "tools/call", map[string]any{"name": "platform_network_product_delivery", "arguments": map[string]any{"installationRef": "unconfigured-probe", "phase": "plan"}})
		raw, _ = json.Marshal(result)
		if !networkReplyFailed(result) || !strings.Contains(string(raw), "NETWORK_PRODUCT_UNCONFIGURED") || strings.Contains(string(raw), credential) {
			t.Fatalf("native typed result failed: %s", raw)
		}
		t.Logf("route=%s fresh native discovery authenticated; actual native plan=NETWORK_PRODUCT_UNCONFIGURED; no credentials returned", route)
	}
}

func TestNetworkProductApprovalArgumentsRemainExact(t *testing.T) {
	digest := strings.Repeat("a", 64)
	args, err := networkProductArguments(networkProductInput{InstallationRef: "reviewed-lab", Phase: "reconcile", ExpectedDigest: digest, Approve: true})
	if err != nil || len(args) != 4 || args["installationRef"] != "reviewed-lab" || args["expectedDigest"] != digest || args["approve"] != true {
		t.Fatalf("approval changed: %#v %v", args, err)
	}
	for _, in := range []networkProductInput{{InstallationRef: "../path", Phase: "plan"}, {InstallationRef: "lab", Phase: "plan", Approve: true}, {InstallationRef: "lab", Phase: "reconcile", Approve: true, ExpectedDigest: "bad"}, {InstallationRef: "lab", Phase: "reconcile", ExpectedDigest: digest}} {
		if _, err := networkProductArguments(in); err == nil {
			t.Fatalf("invalid approval accepted: %#v", in)
		}
	}
}

func TestNetworkProductAsyncArgumentsBindRequestAndReadonlyStatus(t *testing.T) {
	ref := "aa967024-33e2-4b85-a580-c797a5796085"
	digest := strings.Repeat("a", 64)
	start, err := networkProductArguments(networkProductInput{InstallationRef: "customer", Phase: "start", Approve: true, ExpectedDigest: digest, RequestID: ref})
	if err != nil || start["requestID"] != ref || start["expectedDigest"] != digest {
		t.Fatalf("native idempotency binding lost: %#v %v", start, err)
	}
	status, err := networkProductArguments(networkProductInput{InstallationRef: "customer", Phase: "status", JobRef: ref})
	if err != nil || status["jobRef"] != ref || len(status) != 3 {
		t.Fatalf("readonly native status gained execution arguments: %#v %v", status, err)
	}
	for _, in := range []networkProductInput{
		{InstallationRef: "customer", Phase: "start", Approve: true, ExpectedDigest: digest},
		{InstallationRef: "customer", Phase: "start", Approve: true, ExpectedDigest: digest, RequestID: "../path"},
		{InstallationRef: "customer", Phase: "status"},
		{InstallationRef: "customer", Phase: "status", JobRef: ref, Approve: true},
		{InstallationRef: "customer", Phase: "status", JobRef: ref, ExpectedDigest: digest},
		{InstallationRef: "customer", Phase: "reconcile", Approve: true, ExpectedDigest: digest, RequestID: ref},
	} {
		if _, err := networkProductArguments(in); err == nil {
			t.Fatalf("invalid async request accepted: %#v", in)
		}
	}
}

func TestNetworkProductRevision(t *testing.T) {
	in := networkProductInput{InstallationRef: "lab", Phase: "plan", RecipeRevision: strings.Repeat("a", 64)}
	args, err := networkProductArguments(in)
	if err != nil || args["recipeRevision"] != in.RecipeRevision {
		t.Fatal("revision lost")
	}
	in.RecipeRevision = "../other"
	if _, err := networkProductArguments(in); err == nil {
		t.Fatal("accepted path")
	}
}
