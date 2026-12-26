package main

import (
	"context"
	"encoding/base64"
	"fmt"
	"io"
	"net/http"
	"os/exec"
	"strings"
	"testing"
	"time"
)

type managedCubeTransport func(*http.Request) (*http.Response, error)

func (f managedCubeTransport) RoundTrip(r *http.Request) (*http.Response, error) { return f(r) }
func TestManagedCubeScopeFence(t *testing.T) {
	m := managedCustodyMeta{managedCustodyFence: managedCustodyFence{AuthorizationID: "grant", Version: 3, UserID: "user", RuntimeUID: "runtime", ProviderSandboxID: "sandbox", CustodyRef: "credential://agent-session/runtime"}, RuntimeGeneration: "gen", PlanHash: "hash"}
	f := managedCubeFile{agentCustodyFile: agentCustodyFile{PlanHash: "hash"}, Scope: &m.managedCustodyFence, Generation: "gen"}
	if !managedCubeScope(f, m, true) {
		t.Fatal("matching scope rejected")
	}
	newer := m
	newer.Version = 4
	if managedCubeScope(f, newer, true) || !managedCubeScope(f, newer, false) {
		t.Fatal("version fence")
	}
	newer = m
	newer.AuthorizationID = "other"
	if managedCubeScope(f, newer, false) {
		t.Fatal("grant crossover")
	}
	f.Generation = "recreated"
	if managedCubeScope(f, m, false) {
		t.Fatal("runtime generation crossover")
	}
	f.Scope = nil
	if managedCubeScope(f, m, false) {
		t.Fatal("legacy accepted")
	}
}
func TestManagedCubeRequiresVerifiedExactSubject(t *testing.T) {
	old := agentCustodyHTTP
	defer func() { agentCustodyHTTP = old }()
	token := func(sub string) string {
		claims := fmt.Sprintf(`{"iss":"https://db-rw.re8ch.com/auth/v1","aud":"authenticated","sub":%q,"session_id":"sid","exp":%d}`, sub, time.Now().Add(time.Hour).Unix())
		return "e30." + base64.RawURLEncoding.EncodeToString([]byte(claims)) + ".signature"
	}
	count := 0
	agentCustodyHTTP = &http.Client{Transport: managedCubeTransport(func(r *http.Request) (*http.Response, error) {
		count++
		if r.URL.String() != "https://db-rw.re8ch.com/auth/v1/user" {
			t.Fatal("unexpected endpoint")
		}
		return &http.Response{StatusCode: 200, Body: io.NopCloser(strings.NewReader(`{"id":"owner"}`)), Header: make(http.Header)}, nil
	})}
	sid, _, e := managedCubeVerify(context.Background(), agentCustodyTarget{UserID: "owner"}, agentCustodySession{Access: token("owner")})
	if e != nil || sid != "sid" || count != 1 {
		t.Fatal("valid session rejected")
	}
	if _, _, e = managedCubeVerify(context.Background(), agentCustodyTarget{UserID: "owner"}, agentCustodySession{Access: token("other")}); e == nil || count != 1 {
		t.Fatal("cross subject reached GoTrue")
	}
	agentCustodyHTTP = &http.Client{Transport: managedCubeTransport(func(*http.Request) (*http.Response, error) {
		return &http.Response{StatusCode: 401, Body: io.NopCloser(strings.NewReader(`{}`))}, nil
	})}
	if _, _, e = managedCubeVerify(context.Background(), agentCustodyTarget{UserID: "owner"}, agentCustodySession{Access: token("owner")}); e == nil {
		t.Fatal("unverified session accepted")
	}
}

func TestLegacyCleanupCannotTouchManagedOrNewLease(t *testing.T) {
	old := agentCustodyHTTP
	defer func() { agentCustodyHTTP = old }()
	for _, extra := range []string{`,"managedScope":{"authorizationId":"new"}`, `,"expiresAt":"2030-01-01T00:00:00Z"`, `,"planHash":"other"`} {
		calls := 0
		agentCustodyHTTP = &http.Client{Transport: managedCubeTransport(func(r *http.Request) (*http.Response, error) {
			calls++
			if r.Method != "GET" {
				t.Fatal("stale cleanup reached mutation")
			}
			return custodyResponse(200, `{"runtimeUID":"runtime","userId":"owner","custodyRef":"credential://agent-session/runtime","session":{"access_token":"private","refresh_token":"private"}`+extra+`}`), nil
		})}
		if e := cubeCustodyCleanup(context.Background(), "/sandbox/exact/49983", agentCustodyTarget{UID: "runtime", UserID: "owner"}, agentCustodyReceipt{Ref: "credential://agent-session/runtime"}); e == nil || calls != 1 {
			t.Fatal("stale cleanup accepted")
		}
	}
}

func TestManagedCubeDelayedSealCannotCrossRevocation(t *testing.T) {
	dir := t.TempDir()
	m := managedCustodyMeta{managedCustodyFence: managedCustodyFence{AuthorizationID: "grant", Version: 8}}
	run := func(action string, meta managedCustodyMeta) error {
		return exec.Command("/bin/sh", "-c", strings.ReplaceAll(managedCubeTombScript(action, meta), "/root/.re8ch", dir)).Run()
	}
	if run("seal", m) != nil || run("revoke", m) != nil {
		t.Fatal("initial tombstone operation")
	}
	older := m
	older.Version = 7
	if run("seal", older) == nil || run("refresh", older) == nil || run("seal", m) == nil {
		t.Fatal("delayed publication crossed durable revocation")
	}
	next := m
	next.AuthorizationID = "next-owner-grant"
	if run("seal", next) != nil {
		t.Fatal("new distinct authorization blocked")
	}
}

func TestManagedCubeEffectiveLeaseBoundsActualToken(t *testing.T) {
	limit := time.Date(2026, 12, 7, 12, 0, 0, 123456000, time.UTC)
	actual := limit.Add(8 * time.Second)
	if got := managedCubeEffectiveLease(actual, limit); !got.Equal(limit.Truncate(time.Second)) {
		t.Fatal("late token must clamp to SQL lease", got)
	}
	actual = limit.Add(-8 * time.Second)
	if got := managedCubeEffectiveLease(actual, limit); !got.Equal(actual.Truncate(time.Second)) {
		t.Fatal("short token must bound lease", got)
	}
}
