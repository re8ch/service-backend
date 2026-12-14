package main

import (
	"context"
	"encoding/base64"
	"encoding/binary"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"
)

type custodyRoundTrip func(*http.Request) (*http.Response, error)

func (f custodyRoundTrip) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func custodyResponse(status int, body string) *http.Response {
	return &http.Response{StatusCode: status, Body: io.NopCloser(strings.NewReader(body)), Header: make(http.Header)}
}
func TestCustodyRevokeMissingFilesIsIdempotent(t *testing.T) {
	old := agentCustodyHTTP
	t.Cleanup(func() { agentCustodyHTTP = old })
	count := 0
	agentCustodyHTTP = &http.Client{Transport: custodyRoundTrip(func(r *http.Request) (*http.Response, error) {
		count++
		if r.URL.Host != "cube-recovery-proxy.cube-trial.svc.cluster.local" || r.Method != "GET" {
			t.Fatal("unexpected non-private cleanup")
		}
		return custodyResponse(404, ""), nil
	})}
	if err := cubeCustodyCleanup(context.Background(), "/sandbox/exact/49983", agentCustodyTarget{}, agentCustodyReceipt{}); err != nil || count != 3 {
		t.Fatal(err, count)
	}
}
func TestCustodyRevokePendingAndFinalNeverReturnsMaterial(t *testing.T) {
	old := agentCustodyHTTP
	t.Cleanup(func() { agentCustodyHTTP = old })
	target := agentCustodyTarget{UID: "runtime", UserID: "owner"}
	receipt := agentCustodyReceipt{Ref: "credential://agent-session/runtime"}
	body, _ := json.Marshal(map[string]any{"session": agentCustodySession{Access: "private-access", Refresh: "private-refresh"}, "runtimeUID": "runtime", "userId": "owner", "custodyRef": receipt.Ref})
	removed, loggedOut := 0, 0
	agentCustodyHTTP = &http.Client{Transport: custodyRoundTrip(func(r *http.Request) (*http.Response, error) {
		if r.URL.Host == "db-rw.re8ch.com" {
			loggedOut++
			if r.URL.Query().Get("scope") != "local" || r.Header.Get("Authorization") != "Bearer private-access" {
				t.Fatal("logout boundary")
			}
			return custodyResponse(204, ""), nil
		}
		if r.Method == "GET" {
			return custodyResponse(200, string(body)), nil
		}
		if strings.HasSuffix(r.URL.Path, "/process.Process/Start") {
			raw, _ := io.ReadAll(r.Body)
			if strings.Contains(string(raw), "; rm ") {
				removed++
			}
			end := []byte(`{"event":{"end":{"exitCode":0}}}`)
			frame := make([]byte, 5+len(end))
			binary.BigEndian.PutUint32(frame[1:5], uint32(len(end)))
			copy(frame[5:], end)
			return custodyResponse(200, string(frame)), nil
		}
		t.Fatal("unexpected request")
		return nil, nil
	})}
	if err := cubeCustodyCleanup(context.Background(), "/sandbox/exact/49983", target, receipt); err != nil || removed != 3 || loggedOut != 3 {
		t.Fatal(err, removed, loggedOut)
	}
}
func TestCustodyRevokeExpiredAccessRefreshesOnlyInsideOwner(t *testing.T) {
	old := agentCustodyHTTP
	t.Cleanup(func() { agentCustodyHTTP = old })
	target := agentCustodyTarget{UserID: "owner"}
	claims, _ := json.Marshal(map[string]any{"iss": supabaseIssuer, "aud": "authenticated", "sub": "owner", "exp": time.Now().Add(time.Hour).Unix()})
	fresh := "e30." + base64.RawURLEncoding.EncodeToString(claims) + ".sig"
	logouts, refreshes := 0, 0
	agentCustodyHTTP = &http.Client{Transport: custodyRoundTrip(func(r *http.Request) (*http.Response, error) {
		if r.URL.Path == "/auth/v1/token" {
			refreshes++
			raw, _ := io.ReadAll(r.Body)
			if !strings.Contains(string(raw), "private-refresh") || r.URL.Query().Get("grant_type") != "refresh_token" {
				t.Fatal("refresh boundary")
			}
			body, _ := json.Marshal(agentCustodySession{Access: fresh})
			return custodyResponse(200, string(body)), nil
		}
		logouts++
		if logouts == 1 {
			return custodyResponse(401, "{}"), nil
		}
		if r.Header.Get("Authorization") != "Bearer "+fresh {
			t.Fatal("fresh local revocation missing")
		}
		return custodyResponse(204, ""), nil
	})}
	if err := cubeCustodyLogout(context.Background(), target, agentCustodySession{Access: "expired", Refresh: "private-refresh"}); err != nil || logouts != 2 || refreshes != 1 {
		t.Fatal(err, logouts, refreshes)
	}
}
func TestCustodyRejectsForeignPendingBeforeLogout(t *testing.T) {
	old := agentCustodyHTTP
	t.Cleanup(func() { agentCustodyHTTP = old })
	count := 0
	agentCustodyHTTP = &http.Client{Transport: custodyRoundTrip(func(r *http.Request) (*http.Response, error) {
		count++
		return custodyResponse(200, `{"runtimeUID":"other","userId":"other","custodyRef":"credential://other","session":{"access_token":"private","refresh_token":"private"}}`), nil
	})}
	err := cubeCustodyCleanup(context.Background(), "/sandbox/exact/49983", agentCustodyTarget{UID: "runtime", UserID: "owner"}, agentCustodyReceipt{Ref: "credential://agent-session/runtime"})
	if err == nil || count != 1 || strings.Contains(err.Error(), "secret-marker") {
		t.Fatal("foreign cleanup reached authority", count)
	}
}
func TestCustodyDeadlineExecutesDurableRevocation(t *testing.T) {
	s, id, in, stored, calls := custodyFixture(t)
	if _, err := s.agentSessionCustody(context.Background(), id, in); err != nil {
		t.Fatal(err)
	}
	if err := s.expireAgentCustody(context.Background(), in.Target.UID, in.Receipt.Expires.Add(time.Second)); err != nil || *calls != 1 {
		t.Fatal(err, *calls)
	}
	if !strings.Contains((*stored)["data"].(map[string]string)["record"], "revoked") {
		t.Fatal("expiry was metadata-only")
	}
	if err := s.expireAgentCustody(context.Background(), in.Target.UID, in.Receipt.Expires.Add(time.Second)); err != nil || *calls != 2 {
		t.Fatal("revoked expiry replay did not recheck residuals")
	}
}
func TestCustodyLoginMethodsStayMetadataOnly(t *testing.T) {
	_, _, in, _, _ := custodyFixture(t)
	for _, method := range []string{"", "password", "one-time-link"} {
		target := in.Target
		target.LoginMethod = method
		if _, err := agentCustodyValidateTarget(context.Background(), target); err != nil {
			t.Fatal(method, err)
		}
	}
	target := in.Target
	target.LoginMethod = "reset-existing-password"
	if _, err := agentCustodyValidateTarget(context.Background(), target); err == nil {
		t.Fatal("accepted unreviewed login method")
	}
}
