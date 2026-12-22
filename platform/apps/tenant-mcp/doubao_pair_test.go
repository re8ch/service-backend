package main

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestDoubaoPairing(t *testing.T) {
	s, h := doubaoTestServer(t)
	const hub = "https://auth.re8ch.com"
	call := func(method, path, origin, auth, body string) *httptest.ResponseRecorder {
		r := httptest.NewRequest(method, "/doubao/auth/"+path, strings.NewReader(body))
		r.Header.Set("Origin", origin)
		r.Header.Set("Authorization", auth)
		w := httptest.NewRecorder()
		h.ServeHTTP(w, r)
		return w
	}
	auth := "Bearer " + fixtureToken()
	if w := call("OPTIONS", "pair", hub, "", ""); w.Code != 204 || w.Header().Get("Access-Control-Allow-Origin") != hub {
		t.Fatal("preflight")
	}
	if w := call("POST", "pair", "https://example.org", auth, ""); w.Code != http.StatusForbidden || w.Header().Get("Access-Control-Allow-Origin") != "" {
		t.Fatal("untrusted origin")
	}
	if !strings.Contains(call("POST", "pair", hub, "", "").Body.String(), "40101") {
		t.Fatal("missing session")
	}
	issue := func() string {
		w := call("POST", "pair", hub, auth, "")
		var out struct {
			Code string `json:"pairing_code"`
		}
		if json.Unmarshal(w.Body.Bytes(), &out) != nil || len(out.Code) != 43 || w.Header().Get("Cache-Control") != "no-store" {
			t.Fatal("issue")
		}
		return out.Code
	}
	redeem := func(code string) string {
		return call("POST", "login", "", "", `{"app_id":"db_test","login_code":"doubao-code","pairing_code":"`+code+`"}`).Body.String()
	}
	code := issue()
	for _, v := range []string{code, "pair:" + code} {
		if !strings.Contains(call("POST", "fetch-token", "", "", `{"app_id":"db_test","code":"`+v+`"}`).Body.String(), "40004") {
			t.Fatal("pairing used as host code")
		}
	}
	var result struct {
		Code string `json:"code"`
	}
	if json.Unmarshal([]byte(redeem(code)), &result) != nil || len(result.Code) != 43 || result.Code == code {
		t.Fatal("login")
	}
	if !strings.Contains(redeem(code), "40004") {
		t.Fatal("replay")
	}
	if !strings.Contains(call("POST", "fetch-token", "", "", `{"app_id":"db_test","code":"`+result.Code+`"}`).Body.String(), "access_token") {
		t.Fatal("host exchange")
	}
	for change, want := range map[string]string{"expires_at=0": "40004", "subject='different'": "40101"} {
		c := issue()
		if _, err := s.db.Exec("UPDATE doubao_login_codes SET " + change + " WHERE scope='doubao_pair'"); err != nil {
			t.Fatal(err)
		}
		if !strings.Contains(redeem(c), want) {
			t.Fatal("identity mismatch")
		}
	}
}
