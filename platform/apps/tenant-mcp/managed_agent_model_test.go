package main

import (
	"encoding/base64"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestMamDeadline(t *testing.T) {
	now := time.Date(2026, 12, 7, 10, 0, 0, 0, time.UTC)
	m := manFixture(now)
	m.StandingGrantUntil = now.Add(12 * time.Hour).Format(time.RFC3339)
	t.Setenv("AGENT_TOWN_MODEL_CUTOFF", "")
	if _, e := mamDeadline(m, now); e == nil {
		t.Fatal("missing cutoff accepted")
	}
	t.Setenv("AGENT_TOWN_MODEL_CUTOFF", "2026-12-08T00:00:00Z")
	x, e := mamDeadline(m, now)
	if e != nil || x.Format(time.RFC3339) != mamHardCutoff {
		t.Fatal("hard cap missing")
	}
	m.StandingGrantUntil = now.Add(time.Hour).Format(time.RFC3339)
	x, e = mamDeadline(m, now)
	if e != nil || !x.Equal(now.Add(time.Hour)) {
		t.Fatal("standing grant cap missing")
	}
	if _, e = mamDeadline(m, now.Add(2*time.Hour)); e == nil {
		t.Fatal("expired accepted")
	}
	m.RuntimeUID = mamUID
	m.UserID = mamUser
	m.ProviderSandboxID = mamProvider
	m.CustodyRef = "credential://agent-session/" + mamUID
	if !mamEligible(m) {
		t.Fatal("Aurora rejected")
	}
	m.ProviderSandboxID = "different"
	if mamEligible(m) {
		t.Fatal("replacement accepted")
	}
}
func TestMamPrivateSink(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("root private sink fixture")
	}
	python, e := exec.LookPath("python3")
	if e != nil {
		t.Fatal("Python required")
	}
	now := time.Now().UTC().Truncate(time.Second)
	hard, _ := time.Parse(time.RFC3339, mamHardCutoff)
	if !hard.After(now) {
		t.Fatal("fixture customer cutoff already expired")
	}
	root := t.TempDir()
	dir := filepath.Join(root, ".re8ch")
	if os.Mkdir(dir, 0700) != nil {
		t.Fatal("private root")
	}
	m := manFixture(now)
	lease := now.Add(5 * time.Minute)
	expiry := now.Add(time.Hour)
	if hard.Before(expiry) {
		expiry = hard
	}
	enc := func(x any) []byte {
		b, e := json.Marshal(x)
		if e != nil {
			t.Fatal("fixture JSON")
		}
		return b
	}
	claims := base64.RawURLEncoding.EncodeToString(enc(map[string]any{"sub": m.UserID, "session_id": m.SessionID, "exp": lease.Unix()}))
	f := managedCubeFile{agentCustodyFile: agentCustodyFile{Session: agentCustodySession{Access: "." + claims + "."}, Expires: lease, Ref: m.CustodyRef, UID: m.RuntimeUID, Tenant: "re8ch", User: m.UserID}, Scope: &m.managedCustodyFence, Generation: m.RuntimeGeneration}
	if os.WriteFile(filepath.Join(dir, "session.json"), enc(f), 0600) != nil {
		t.Fatal("session")
	}
	raw := enc(mamCredential{strings.Repeat("fixture-private-", 3), expiry, m.RuntimeUID, m.UserID, "re8ch", "credential://agent-model/" + m.RuntimeUID, m.AuthorizationID})
	proof := mamProof{SHA: manHash(raw), AuthorizationID: m.AuthorizationID, RuntimeUID: m.RuntimeUID, UserID: m.UserID, ProviderID: m.ProviderSandboxID, SessionID: m.SessionID, Lease: lease.Format("2006-01-02T15:04:05.000000+00:00"), Generation: m.RuntimeGeneration, ExpiresAt: expiry}
	run := func(p mamProof, action string) bool {
		p.Action = action
		cmd := exec.Command(python, "-I", "-B", "-", base64.StdEncoding.EncodeToString(enc(p)))
		cmd.Dir = root
		cmd.Stdin = strings.NewReader(mamGuest)
		return cmd.Run() == nil
	}
	if run(proof, "inspect") {
		t.Fatal("absent reported ready")
	}
	if !run(proof, "reserve") {
		t.Fatal("reservation failed")
	}
	// A repeated invocation cannot send another upload, including after a lost response.
	if run(proof, "reserve") {
		t.Fatal("duplicate reservation accepted")
	}
	pending := filepath.Join(dir, "model-pending-"+proof.SHA)
	if os.WriteFile(pending, raw, 0600) != nil {
		t.Fatal("private multipart fixture")
	}
	if !run(proof, "commit") || !run(proof, "inspect") {
		t.Fatal("exact pending recovery failed")
	}
	file := filepath.Join(dir, "model-credential.json")
	h, e := os.Open(file)
	if e != nil {
		t.Fatal("missing private credential")
	}
	ok := manPrivate(h, false)
	h.Close()
	if !ok {
		t.Fatal("credential permissions")
	}
	bad := proof
	bad.AuthorizationID = "other"
	if run(bad, "inspect") || run(bad, "commit") {
		t.Fatal("other grant accepted")
	}
	bad = proof
	bad.ExpiresAt = now.Add(-time.Second)
	if run(bad, "inspect") {
		t.Fatal("expired accepted")
	}
	tomb := filepath.Join(dir, "managed-revoked-"+manHash([]byte(m.AuthorizationID)))
	if os.WriteFile(tomb, []byte("revoked"), 0600) != nil || run(proof, "inspect") {
		t.Fatal("revoked accepted")
	}
	os.Remove(tomb)
	if os.Remove(file) != nil || os.Symlink("session.json", file) != nil || run(proof, "inspect") {
		t.Fatal("symlink accepted")
	}
	os.Remove(file)
	// An uncertain empty upload is fenced across restart, without a blind resend.
	if run(proof, "reserve") {
		t.Fatal("durable attempt replayed")
	}
}
