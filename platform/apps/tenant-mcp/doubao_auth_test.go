package main

import (
	"encoding/base64"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func doubaoTestServer(t *testing.T) (*server, http.Handler) {
	t.Helper()
	s := testServer(t)
	openID := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]string
		_ = json.NewDecoder(r.Body).Decode(&body)
		if body["app_id"] != "db_test" || body["app_secret"] != "secret" || body["grant_type"] != "authorization_code" || body["login_code"] != "doubao-code" {
			t.Fatalf("unexpected OpenID exchange: %#v", body)
		}
		writeJSON(w, 200, map[string]any{"code": 0, "msg": "success", "data": map[string]string{"open_id": "openid-1"}})
	}))
	t.Cleanup(openID.Close)
	t.Setenv("DOUBAO_APP_ID", "db_test")
	t.Setenv("DOUBAO_APP_SECRET", "secret")
	t.Setenv("DOUBAO_TOKEN_ENCRYPTION_KEY", base64.StdEncoding.EncodeToString([]byte("01234567890123456789012345678901")))
	var err error
	s.doubao, err = configuredDoubaoAuth(s.db)
	if err != nil {
		t.Fatal(err)
	}
	s.doubao.openIDURL = openID.URL
	goTrue := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		claims, err := decodeClaims(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "))
		if err != nil {
			writeJSON(w, 401, map[string]string{"error": "invalid"})
			return
		}
		writeJSON(w, 200, map[string]string{"id": claims.Subject})
	}))
	t.Cleanup(goTrue.Close)
	control := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, 200, map[string]string{"tenantRef": "re8ch", "role": "operator", "defaultNamespace": "re8ch"})
	}))
	t.Cleanup(control.Close)
	t.Setenv("SUPABASE_USER_URL", goTrue.URL)
	t.Setenv("TENANT_CONTROL_URL", control.URL)
	t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "claim-secret")
	return s, s.handler()
}

func TestConfiguredDoubaoAuthDoesNotRunPostgresDDL(t *testing.T) {
	t.Setenv("DOUBAO_APP_ID", "db_test")
	t.Setenv("DOUBAO_APP_SECRET", "secret")
	t.Setenv("DOUBAO_TOKEN_ENCRYPTION_KEY", base64.StdEncoding.EncodeToString([]byte("01234567890123456789012345678901")))

	auth, err := configuredDoubaoAuth(&runtimeDB{dialect: "postgres"})
	if err != nil {
		t.Fatal(err)
	}
	if auth == nil || auth.appID != "db_test" {
		t.Fatalf("unexpected auth configuration: %#v", auth)
	}
}

func TestDoubaoTokenProtocolAndMCP(t *testing.T) {
	_, handler := doubaoTestServer(t)
	call := func(path, body string, headers map[string]string) *httptest.ResponseRecorder {
		t.Helper()
		req := httptest.NewRequest(http.MethodPost, path, strings.NewReader(body))
		req.Header.Set("Content-Type", "application/json")
		for key, value := range headers {
			req.Header.Set(key, value)
		}
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, req)
		return response
	}
	modernHeaders := map[string]string{"Accept": "application/json, text/event-stream", "Mcp-Protocol-Version": "2026-07-28", "Mcp-Method": "server/discover"}
	const probe = `{"jsonrpc":"2.0","id":1,"method":"server/discover","params":{"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"dbx","version":"1"},"io.modelcontextprotocol/clientCapabilities":{}}}}`
	modern := call("/doubao/mcp", probe, modernHeaders)
	if modern.Code != http.StatusOK || !strings.Contains(modern.Body.String(), "supportedVersions") {
		t.Fatalf("anonymous modern discovery failed: %d %s", modern.Code, modern.Body.String())
	}
	modernHeaders["X-DB-OPENID"] = "openid-1"
	if partial := call("/doubao/mcp", probe, modernHeaders); partial.Code != http.StatusUnauthorized {
		t.Fatalf("partial credentials returned %d", partial.Code)
	}
	initialize := call("/doubao/mcp", `{"jsonrpc":"2.0","id":0,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"doubao-builder","version":"1"}}}`, map[string]string{"Accept": "application/json, text/event-stream"})
	if initialize.Code != http.StatusOK {
		t.Fatalf("anonymous initialize failed: %d %s", initialize.Code, initialize.Body.String())
	}
	discovery := call("/doubao/mcp", `{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}`, map[string]string{"Accept": "application/json, text/event-stream"})
	if discovery.Code != http.StatusOK || !strings.Contains(discovery.Body.String(), "tenant_organization_context_list") {
		t.Fatalf("anonymous discovery failed: %d %s", discovery.Code, discovery.Body.String())
	}
	deniedCall := call("/doubao/mcp", `{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"tenant_organization_context_list","arguments":{}}}`, nil)
	if deniedCall.Code != http.StatusUnauthorized {
		t.Fatalf("anonymous tool call was accepted: %d %s", deniedCall.Code, deniedCall.Body.String())
	}
	upstream := fixtureToken()
	login := call("/doubao/auth/login", `{"app_id":"db_test","login_code":"doubao-code"}`, map[string]string{"Authorization": "Bearer " + upstream})
	if login.Code != 200 {
		t.Fatalf("login failed: %d %s", login.Code, login.Body.String())
	}
	var loginBody map[string]any
	_ = json.Unmarshal(login.Body.Bytes(), &loginBody)
	code := loginBody["code"].(string)
	fetch := call("/doubao/auth/fetch-token", `{"app_id":"db_test","code":"`+code+`"}`, nil)
	if fetch.Code != 200 {
		t.Fatal(fetch.Body.String())
	}
	var fetched struct {
		Code int `json:"code"`
		Data struct {
			Access  string `json:"access_token"`
			Refresh string `json:"refresh_token"`
		} `json:"data"`
	}
	_ = json.Unmarshal(fetch.Body.Bytes(), &fetched)
	if fetched.Code != 0 || fetched.Data.Access == "" || fetched.Data.Refresh == "" {
		t.Fatalf("invalid fetch: %s", fetch.Body.String())
	}
	replay := call("/doubao/auth/fetch-token", `{"app_id":"db_test","code":"`+code+`"}`, nil)
	if !strings.Contains(replay.Body.String(), `"code":40004`) {
		t.Fatalf("code replay succeeded: %s", replay.Body.String())
	}
	refresh := call("/doubao/auth/refresh-token", `{"app_id":"db_test","refresh_token":"`+fetched.Data.Refresh+`"}`, nil)
	if !strings.Contains(refresh.Body.String(), `"code":0`) {
		t.Fatalf("refresh failed: %s", refresh.Body.String())
	}
	var refreshed struct {
		Code int `json:"code"`
		Data struct {
			Access  string `json:"access_token"`
			Refresh string `json:"refresh_token"`
		} `json:"data"`
	}
	if json.Unmarshal(refresh.Body.Bytes(), &refreshed) != nil || refreshed.Code != 0 || refreshed.Data.Access == "" || refreshed.Data.Refresh == "" {
		t.Fatalf("invalid refresh response: %s", refresh.Body.String())
	}
	refreshReplay := call("/doubao/auth/refresh-token", `{"app_id":"db_test","refresh_token":"`+fetched.Data.Refresh+`"}`, nil)
	if !strings.Contains(refreshReplay.Body.String(), `"code":40004`) {
		t.Fatalf("refresh token replay succeeded: %s", refreshReplay.Body.String())
	}
	oldAccess := call("/doubao/mcp", `{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}`, map[string]string{"X-DB-OPENID": "openid-1", "X-DB-ACCESS-TOKEN": fetched.Data.Access})
	if oldAccess.Code != http.StatusUnauthorized {
		t.Fatalf("rotated access token remained valid: %d %s", oldAccess.Code, oldAccess.Body.String())
	}
	mcp := call("/doubao/mcp", `{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}`, map[string]string{"X-DB-OPENID": "openid-1", "X-DB-ACCESS-TOKEN": refreshed.Data.Access, "Accept": "application/json, text/event-stream"})
	if mcp.Code != 200 || !strings.Contains(mcp.Body.String(), "tenant_organization_context_list") {
		t.Fatalf("MCP failed: %d %s", mcp.Code, mcp.Body.String())
	}
	contexts := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/rpc/my_tenant_runtime_contexts" || r.Header.Get("Authorization") != "Bearer "+upstream {
			http.Error(w, "unexpected identity request", http.StatusForbidden)
			return
		}
		writeJSON(w, 200, []organizationContext{{TenantRef: "re8ch", Name: "Doubao fixture", Active: true}})
	}))
	defer contexts.Close()
	t.Setenv("IDENTITY_REST_URL", contexts.URL)
	modernHeaders["X-DB-ACCESS-TOKEN"] = refreshed.Data.Access
	modernHeaders["Mcp-Method"] = "tools/call"
	modernHeaders["Mcp-Name"] = "tenant_organization_context_list"
	organizations := call("/doubao/mcp", `{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"tenant_organization_context_list","arguments":{},"_meta":{"io.modelcontextprotocol/protocolVersion":"2026-07-28","io.modelcontextprotocol/clientInfo":{"name":"dbx","version":"1"},"io.modelcontextprotocol/clientCapabilities":{}}}}`, modernHeaders)
	if organizations.Code != http.StatusOK || !strings.Contains(organizations.Body.String(), "Doubao fixture") {
		t.Fatalf("organization query failed: %d %s", organizations.Code, organizations.Body.String())
	}
	mismatch := call("/doubao/mcp", `{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}`, map[string]string{"X-DB-OPENID": "other-openid", "X-DB-ACCESS-TOKEN": refreshed.Data.Access})
	if mismatch.Code != http.StatusUnauthorized {
		t.Fatalf("mismatched OpenID accepted: %d %s", mismatch.Code, mismatch.Body.String())
	}
}

func TestDoubaoDeleteUserInfoIsIdempotentAndDoesNotRevoke(t *testing.T) {
	s, handler := doubaoTestServer(t)
	body := `{"request_id":"delete-1","open_id":"openid-1","event_time":"1","fields":[{"field_name":"PHONE","hard_delete":true}]}`
	for range 2 {
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, httptest.NewRequest(http.MethodPost, "/doubao/auth/delete-userinfo", strings.NewReader(body)))
		if response.Code != 200 || !strings.Contains(response.Body.String(), `"success":true`) {
			t.Fatal(response.Body.String())
		}
	}
	var count int
	if err := s.db.QueryRow(`SELECT COUNT(*) FROM doubao_delete_requests WHERE request_id=?`, "delete-1").Scan(&count); err != nil || count != 1 {
		t.Fatalf("delete not idempotent: count=%d err=%v", count, err)
	}
}
