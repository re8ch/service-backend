package main

import (
	"bytes"
	"context"
	"encoding/json"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func maeFixture(now time.Time) (maeInput, maeTask) {
	task := maeTask{Channel: "re8ch-tasks", Task: "github:re8ch/service-backend:4281", Repository: "re8ch/service-backend", URL: "https://github.com/re8ch/service-backend/issues/4281", State: "in_progress", ClaimedBy: maeAgent, ClaimRevision: 7, ClaimExpires: now.Add(10 * time.Minute).Format(time.RFC3339), Updated: now.Format(time.RFC3339)}
	event := "codex-" + manHash([]byte(maeAgent + "\x1f" + task.Task + "\x1f" + task.Updated))[:40]
	return maeInput{Action: "submit", Channel: task.Channel, Task: task.Task, ClaimRevision: 7, Envelope: maeEnvelope{event, task.Repository, strings.Repeat("a", 40), task.URL, "Review task", "Untrusted task summary", task.Task}}, task
}
func TestMaeClaimAndSourceBoundary(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	in, task := maeFixture(now)
	if _, e := maeValidate(in, task, now); e != nil {
		t.Fatal("valid owned task rejected")
	}
	cases := []func(*maeInput, *maeTask){
		func(i *maeInput, x *maeTask) { i.ClaimRevision-- }, func(i *maeInput, x *maeTask) { x.ClaimedBy = "centurion-nebula" }, func(i *maeInput, x *maeTask) { x.ClaimExpires = now.Add(-time.Second).Format(time.RFC3339) }, func(i *maeInput, x *maeTask) { x.State = "completed" }, func(i *maeInput, x *maeTask) { i.Envelope.Repository = "attacker/repo" }, func(i *maeInput, x *maeTask) { i.Envelope.Revision = "main" }, func(i *maeInput, x *maeTask) { i.Envelope.EventID = "codex-" + strings.Repeat("b", 40) }, func(i *maeInput, x *maeTask) { i.Envelope.Task = "other-task" }, func(i *maeInput, x *maeTask) { i.Envelope.Context = strings.Repeat("x", 30001) }, func(i *maeInput, x *maeTask) { i.Action = "exec" },
		func(i *maeInput, x *maeTask) { i.Envelope.Context = "sk-" + strings.Repeat("a", 32) }, func(i *maeInput, x *maeTask) { i.Envelope.URL = "https://attacker.example/" },
	}
	for n, edit := range cases {
		i, x := in, task
		edit(&i, &x)
		if _, e := maeValidate(i, x, now); e == nil {
			t.Fatalf("accepted invalid task %d", n)
		}
	}
}
func TestMaeOffAndCredentialSeparation(t *testing.T) {
	t.Setenv("MANAGED_AGENT_EVENT_TRANSPORT", "")
	w := httptest.NewRecorder()
	r := httptest.NewRequest("POST", "/internal/managed-agent-event", strings.NewReader(`{"action":"exec"}`))
	(&server{}).managedAgentEventHTTP(w, r)
	if w.Code != 503 {
		t.Fatal("default enabled")
	}
	t.Setenv("MANAGED_AGENT_EVENT_TRANSPORT", "enabled")
	w = httptest.NewRecorder()
	(&server{}).managedAgentEventHTTP(w, r)
	if w.Code != 401 {
		t.Fatal("plain unauthenticated request accepted")
	}
	var in maeInput
	if manDecode(strings.NewReader(`{"action":"submit","url":"https://attacker.example","command":"id"}`), 48000, &in) == nil {
		t.Fatal("arbitrary command fields accepted")
	}
}
func TestMaeManifestScopeAndBudgetStop(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	in, _ := maeFixture(now)
	m := manFixture(now)
	raw, _ := json.Marshal(in.Envelope)
	p := maeManifest{1, maeContract, in.Envelope.EventID, manHash([]byte(in.Envelope.EventID)), manHash(raw), manHash(nil), in.Envelope.Repository, in.Envelope.Revision, in.Envelope.Revision, in.Task, in.ClaimRevision, m.AuthorizationID, m.RuntimeUID, m.UserID, m.ProviderSandboxID, m.CustodyRef, m.SessionID, m.RuntimeGeneration, now.Add(time.Minute)}
	if !maeManifestMatches(p, m, in, raw, now) {
		t.Fatal("valid manifest rejected")
	}
	p.Expires = now.Add(-time.Minute)
	if maeManifestMatches(p, m, in, raw, now) {
		t.Fatal("expired start accepted")
	}
	in.Action = "result"
	if !maeManifestMatches(p, m, in, raw, now) {
		t.Fatal("budget stop discarded existing result")
	}
	p.Authorization = "other"
	if maeManifestMatches(p, m, in, raw, now) {
		t.Fatal("other grant accepted")
	}
}
func TestMaeSourcePaths(t *testing.T) {
	for _, path := range []string{"../escape", "/absolute", "a/../b", "a/.git/config", ".GIT/hooks/run", "a\\b", "line\nname"} {
		if maeSafePath(path) {
			t.Fatal("unsafe path accepted")
		}
	}
	if !maeSafePath("src/regular.go") {
		t.Fatal("normal path denied")
	}
}
func TestMaeRealShallowBundle(t *testing.T) {
	if _, e := exec.LookPath("git"); e != nil {
		t.Fatal("Git required")
	}
	parent := t.TempDir()
	source := filepath.Join(parent, "source")
	os.Mkdir(source, 0700)
	git := func(dir string, args ...string) string {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-c", "core.hooksPath=/dev/null", "-C", dir}, args...)...)
		cmd.Env = append(os.Environ(), "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_AUTHOR_NAME=Fixture", "GIT_AUTHOR_EMAIL=fixture@example.test", "GIT_COMMITTER_NAME=Fixture", "GIT_COMMITTER_EMAIL=fixture@example.test")
		b, e := cmd.CombinedOutput()
		if e != nil {
			t.Fatalf("fixture git failed: %s", b)
		}
		return strings.TrimSpace(string(b))
	}
	git(source, "init", ".")
	os.WriteFile(filepath.Join(source, "regular.txt"), []byte("original\n"), 0600)
	git(source, "add", "regular.txt")
	git(source, "-c", "commit.gpgsign=false", "commit", "-m", "first")
	os.WriteFile(filepath.Join(source, "regular.txt"), []byte("next\n"), 0600)
	git(source, "add", "regular.txt")
	git(source, "-c", "commit.gpgsign=false", "commit", "-m", "second")
	sha := git(source, "rev-parse", "HEAD")
	bare := filepath.Join(parent, "bare")
	os.Mkdir(bare, 0700)
	git(bare, "init", "--bare", ".")
	git(bare, "-c", "protocol.file.allow=always", "fetch", "--depth=1", "file://"+source, sha)
	bundle, e := maeSourceBundle(context.Background(), bare, sha)
	if e != nil {
		t.Fatal("bundle build rejected")
	}
	b, e := os.ReadFile(bundle.path)
	if e != nil || manHash(b) != bundle.sha {
		t.Fatal("bundle digest mismatch")
	}
	clone := filepath.Join(parent, "clone")
	os.Mkdir(clone, 0700)
	git(clone, "init", ".")
	// Bundles omit the shallow boundary. Restore only the exact provider-bound
	// commit, as UID10001 does in the guest, before walking/verifying history.
	if os.WriteFile(filepath.Join(clone, ".git", "shallow"), []byte(sha+"\n"), 0600) != nil {
		t.Fatal("shallow manifest")
	}
	git(clone, "bundle", "verify", bundle.path)
	git(clone, "-c", "protocol.file.allow=always", "fetch", bundle.path, "refs/heads/provider-source")
	git(clone, "checkout", "--detach", sha)
	git(clone, "fsck", "--full")
	if git(clone, "log", "--format=%H") != sha {
		t.Fatal("unexpected history")
	}
	git(clone, "checkout", "--detach", sha)
	if git(clone, "rev-parse", "HEAD") != sha {
		t.Fatal("wrong source")
	}
	got, _ := os.ReadFile(filepath.Join(clone, "regular.txt"))
	if !bytes.Equal(got, []byte("next\n")) {
		t.Fatal("wrong source bytes")
	}
	// A tracked symlink never becomes an implicit trusted root write.
	if os.Symlink("/root/.re8ch/session.json", filepath.Join(source, "unsafe")) != nil {
		t.Fatal("symlink fixture")
	}
	git(source, "add", "unsafe")
	git(source, "-c", "commit.gpgsign=false", "commit", "-m", "symlink")
	other := git(source, "rev-parse", "HEAD")
	git(bare, "-c", "protocol.file.allow=always", "fetch", "--depth=1", "file://"+source, other)
	if _, e = maeSourceBundle(context.Background(), bare, other); e == nil {
		t.Fatal("tracked symlink accepted")
	}
}

func TestMaeReceiptCannotInventCompletionOrExportCredentials(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	p := maeManifest{EventID: "codex-test", EventSHA: manHash(nil), EnvelopeSHA: manHash([]byte("envelope")), Revision: strings.Repeat("a", 40), Repository: "re8ch/service-backend", Task: "task-0001", ClaimRevision: 7, Authorization: "auth", Runtime: "runtime", Expires: now}
	out := maeReply{State: "completed", EventID: p.EventID, EventSHA: p.EventSHA, EnvelopeSHA: p.EnvelopeSHA, Revision: p.Revision, Task: p.Task, ClaimRevision: p.ClaimRevision, Authorization: p.Authorization, Runtime: p.Runtime, Expires: p.Expires, SourceReady: true, ReportSHA: manHash(nil), PatchSHA: manHash(nil), Receipt: map[string]any{"event_id": p.EventID, "source_repository": p.Repository, "source_revision": p.Revision, "task_ref": p.Task, "report_sha256": manHash(nil), "patch_sha256": manHash(nil)}}
	if !maeReplyMatches(out, p) {
		t.Fatal("valid private result rejected")
	}
	out.Receipt["access_token"] = "fixture"
	if maeReplyMatches(out, p) {
		t.Fatal("credential field accepted")
	}
	delete(out.Receipt, "access_token")
	out.Receipt["source_revision"] = strings.Repeat("b", 40)
	if maeReplyMatches(out, p) {
		t.Fatal("wrong result source accepted")
	}
	out.Receipt["source_revision"] = p.Revision
	out.SourceReady = false
	if maeReplyMatches(out, p) {
		t.Fatal("completion without source proof accepted")
	}
}
