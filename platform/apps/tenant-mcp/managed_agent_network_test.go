package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

func manFixture(now time.Time) managedCustodyMeta {
	var m managedCustodyMeta
	m.AuthorizationID = "10000000-0000-4000-8000-000000000001"
	m.ActorUserID = "20000000-0000-4000-8000-000000000002"
	m.RuntimeUID = "30000000-0000-4000-8000-000000000003"
	m.SessionID = "40000000-0000-4000-8000-000000000004"
	m.UserID = "a5881e3d-c8ca-4662-9d0f-bd41b3e79dcd"
	m.ProviderSandboxID = "sandbox-1"
	m.CustodyRef = "credential://agent-session/" + m.RuntimeUID
	m.ExpectedEmail = "agent@example.test"
	m.OrganizationRef = "re8ch"
	m.Purpose = "managed-admin-agent"
	m.LoginMethod = "one-time-link"
	m.AgentManaged = true
	started := true
	m.LoginStarted = &started
	m.RuntimeGeneration = "1"
	m.Version = 5
	m.State = "sealed"
	m.PlanHash = manHash(nil)
	m.LeaseUntil = now.Add(10 * time.Minute).UTC().Format(time.RFC3339)
	m.ExpiresAt, m.GrantExpiresAt = m.LeaseUntil, m.LeaseUntil
	return m
}

func manTestHosts(ip string) map[string][]string {
	hosts := make(map[string][]string)
	for _, h := range manHosts {
		hosts[h] = []string{ip}
	}
	return hosts
}

type manFake struct {
	s                     manGetReply
	now                   func() time.Time
	beforeApply           func(manIntent)
	ip                    string
	reads, plans, applies int
	j                     manIntent
	commitOnApply         bool
}

func (f *manFake) get(context.Context, string) (manGetReply, error) { f.reads++; return f.s, nil }
func (f *manFake) plan(_ context.Context, j manIntent) (manReconcileReply, error) {
	f.plans++
	return manReconcileReply{manGetReply: manGetReply{SandboxID: j.Provider, NetworkHandle: j.Handle, RestrictedHTTPS: true, PolicyHash: manPolicy, ProposedPolicyHash: manPolicy, ResolutionHash: manHash([]byte(f.ip)), ResolvedHosts: manTestHosts(f.ip)}}, nil
}
func (f *manFake) apply(_ context.Context, j manIntent) error {
	f.applies++
	if f.beforeApply != nil {
		f.beforeApply(j)
	}
	f.j = j
	if f.commitOnApply {
		f.commit()
	}
	return manBad // Simulate a lost reply, even when the commit persisted.
}
func (f *manFake) commit() {
	f.s.ResolutionHash = f.j.Proposal.Resolution
	f.s.ResolvedHosts = f.j.Proposal.Hosts
	f.s.ResolutionExpiresAt = f.now().Add(time.Minute).Format(time.RFC3339Nano)
}

type manHarness struct {
	w                  manEngine
	m                  managedCustodyMeta
	f                  *manFake
	path               string
	clock              time.Time
	fence              manFence
	permits, published int
	last               [2]manEndpoint
}

func manSetup(t *testing.T) *manHarness {
	t.Helper()
	parent := t.TempDir()
	if os.Chmod(parent, 0700) != nil {
		t.Fatal("private parent")
	}
	h := &manHarness{clock: time.Date(2026, 1, 2, 3, 4, 5, 0, time.UTC), path: filepath.Join(parent, "network"), fence: manFence{Node: "node", Pod: "pod", Controller: "controller", Cubelet: "container"}}
	h.m = manFixture(h.clock)
	now := func() time.Time { return h.clock }
	h.f = &manFake{s: manGetReply{SandboxID: h.m.ProviderSandboxID, NetworkHandle: "handle-1", PolicyHash: manPolicy, RestrictedHTTPS: true}, now: now, ip: "8.8.8.8"}
	h.w = manEngine{now: now, native: h.f,
		permit: func(_ context.Context, m managedCustodyMeta) (managedCustodyMeta, error) { h.permits++; return m, nil },
		guard:  func(context.Context, agentCustodyTarget, managedCustodyMeta) (manFence, error) { return h.fence, nil },
		publish: func(_ context.Context, _ managedCustodyMeta, ep [2]manEndpoint) error {
			h.last = ep
			h.published++
			return nil
		},
	}
	h.reopen(t)
	t.Cleanup(func() { h.w.store.close() })
	return h
}

func (h *manHarness) reopen(t *testing.T) {
	t.Helper()
	if h.w.store != nil {
		h.w.store.close()
	}
	var err error
	h.w.store, err = manOpen(h.path)
	if err != nil {
		t.Fatal("open durable store")
	}
}

func TestManJournalRestart(t *testing.T) {
	h := manSetup(t)
	ctx := context.Background()
	if dup, err := manOpen(h.path); err == nil {
		dup.close()
		t.Fatal("second owner opened journal")
	}
	h.f.beforeApply = func(j manIntent) {
		var onDisk manIntent
		ok, err := h.w.store.read("runtime-"+manHash([]byte(h.m.RuntimeUID)), &onDisk)
		if err != nil || !ok || !onDisk.Pending || onDisk.Key != j.Key || onDisk.Proposal.Resolution != j.Proposal.Resolution {
			t.Fatal("write reached native before intent")
		}
	}
	if h.w.one(ctx, h.m) == nil || h.f.applies != 1 || h.published != 0 {
		t.Fatal("unknown apply published")
	}
	h.reopen(t)
	if h.w.one(ctx, h.m) == nil || h.f.plans != 1 || h.f.applies != 1 {
		t.Fatal("uncommitted intent replayed")
	}
	h.f.commit()
	if h.w.one(ctx, h.m) != nil || h.f.applies != 1 || h.f.plans != 1 || h.published != 1 {
		t.Fatal("persisted commit not recovered by inspection")
	}
}

func TestManIneligibleLeaseDoesNotCallNetwork(t *testing.T) {
	for _, state := range []string{"sealed", "refreshing", "login_started"} {
		t.Run(state, func(t *testing.T) {
			h := manSetup(t)
			h.m.State = state
			if state != "login_started" {
				h.clock = h.clock.Add(10 * time.Minute)
			}
			if h.w.one(context.Background(), h.m) == nil || h.f.reads != 0 || h.f.plans != 0 || h.f.applies != 0 || h.permits != 0 {
				t.Fatal("ineligible row reached I/O")
			}
		})
	}
}

func TestManPostCommitFences(t *testing.T) {
	for _, change := range []string{"revoke", "version", "runtime"} {
		t.Run(change, func(t *testing.T) {
			h := manSetup(t)
			h.f.commitOnApply = true
			h.f.beforeApply = func(manIntent) {
				if change == "runtime" {
					h.fence.Cubelet = "replacement"
					return
				}
				h.w.guard = h.w.guard // The engine already holds its dependency value.
			}
			h.w.permit = func(_ context.Context, m managedCustodyMeta) (managedCustodyMeta, error) {
				if h.f.applies != 0 {
					switch change {
					case "revoke":
						return managedCustodyMeta{}, manBad
					case "version":
						m.Version++
					}
				}
				return m, nil
			}
			if h.w.one(context.Background(), h.m) == nil || h.f.applies != 1 || h.published != 0 {
				t.Fatal("post-commit fence did not prevent publication")
			}
		})
	}
}

func TestManRejectChangedBindingAfterRestart(t *testing.T) {
	for _, change := range []string{"node", "handle", "generation", "provider"} {
		t.Run(change, func(t *testing.T) {
			h := manSetup(t)
			h.f.commitOnApply = true
			ctx := context.Background()
			if h.w.one(ctx, h.m) != nil {
				t.Fatal("initial commit")
			}
			h.reopen(t)
			reads := h.f.reads
			switch change {
			case "node":
				h.fence.Node = "different-node"
			case "handle":
				h.f.s.NetworkHandle = "handle-2"
			case "generation":
				h.m.RuntimeGeneration = "2"
			case "provider":
				h.m.ProviderSandboxID = "sandbox-2"
				h.f.s.SandboxID = h.m.ProviderSandboxID
			}
			if h.w.one(ctx, h.m) == nil || h.f.plans != 1 || h.f.applies != 1 || h.published != 1 || (change == "node" && h.f.reads != reads) {
				t.Fatal("binding change accepted")
			}
		})
	}
}

func TestManExpiredResolutionRenewsWithChangedDNS(t *testing.T) {
	h := manSetup(t)
	h.f.commitOnApply = true
	ctx := context.Background()
	if h.w.one(ctx, h.m) != nil {
		t.Fatal("initial commit")
	}
	h.clock = h.clock.Add(2 * time.Minute)
	h.f.s.ResolutionHash = ""
	h.f.s.ResolvedHosts = nil
	h.f.s.ResolutionExpiresAt = ""
	h.f.ip = "1.1.1.1"
	h.m.State = "refreshing"
	h.m.Version++
	lease := h.clock.Add(15 * time.Second)
	h.m.LeaseUntil = lease.Format(time.RFC3339)
	h.m.ExpiresAt = h.m.LeaseUntil
	if h.w.one(ctx, h.m) != nil || h.f.applies != 2 || h.published != 2 || h.last[0].IPs[0] != h.f.ip || !h.last[0].Until.Equal(lease) || !h.last[1].Until.Equal(lease) {
		t.Fatal("approved policy did not renew and clip to managed lease")
	}
}

func TestManNativeEvidence(t *testing.T) {
	for _, change := range []string{"host", "private", "duplicate", "ttl", "hash", "policy", "unchanged"} {
		t.Run(change, func(t *testing.T) {
			h := manSetup(t)
			ctx := context.Background()
			if change == "unchanged" {
				h.f.s.ResolutionHash = manHash([]byte(h.f.ip))
				h.f.s.ResolvedHosts = manTestHosts(h.f.ip)
				h.f.s.ResolutionExpiresAt = h.clock.Add(time.Minute).Format(time.RFC3339)
			}
			if h.w.one(ctx, h.m) == nil {
				t.Fatal("no commit yet")
			}
			h.f.commit()
			h.f.s.ResolvedHosts = manTestHosts(h.f.ip)
			switch change {
			case "host":
				h.f.s.ResolvedHosts["extra.example.test"] = []string{"8.8.8.8"}
			case "private":
				h.f.s.ResolvedHosts[manHosts[0]] = []string{"100.64.1.2"}
			case "duplicate":
				h.f.s.ResolvedHosts[manHosts[1]] = []string{"8.8.8.8", "8.8.8.8"}
			case "ttl":
				h.f.s.ResolutionExpiresAt = h.clock.Add(121 * time.Second).Format(time.RFC3339)
			case "hash":
				h.f.s.ResolutionHash = manHash([]byte("another proposal"))
			case "policy":
				h.f.s.PolicyHash = manHash([]byte("another policy"))
			}
			if h.w.one(ctx, h.m) == nil || h.f.applies != 1 || h.published != 0 {
				t.Fatal("bad persisted evidence accepted")
			}
		})
	}
	for _, bad := range []string{`{"converged":true}`, `{"commitKey":"fake"}`, `{"idempotencyKey":"fake"}`, `{} {}`, `null` + strings.Repeat(" ", manLimit)} {
		if manDecode(strings.NewReader(bad), manLimit, new(manGetReply)) == nil {
			t.Fatal("invalid GET wire accepted")
		}
	}
}

func TestManReconcileWire(t *testing.T) {
	j := manIntent{Before: manPolicy, Provider: "sandbox-1", Handle: "handle-1", Key: "test-key", Proposal: manProposal{Resolution: manHash(nil)}}
	for _, dry := range []bool{true, false} {
		b, err := json.Marshal(manRequest(j, dry))
		var fields map[string]json.RawMessage
		if err != nil || json.Unmarshal(b, &fields) != nil || len(fields) != 6 {
			t.Fatal("unexpected reconcile fields")
		}
		var compact bytes.Buffer
		if json.Compact(&compact, []byte(manConfig)) != nil || !bytes.Equal(fields["cubeNetworkConfig"], compact.Bytes()) {
			t.Fatal("policy was modified")
		}
		if dry {
			if string(fields["dryRun"]) != "true" || fields["expectedResolutionHash"] != nil {
				t.Fatal("preview arguments")
			}
		} else if fields["dryRun"] != nil || string(fields["expectedResolutionHash"]) != `"`+j.Proposal.Resolution+`"` {
			t.Fatal("apply arguments")
		}
	}
}

func TestManBatchIsolatesAgentFailure(t *testing.T) {
	a, b := manSetup(t), manSetup(t)
	b.m.UserID = "789281c2-4061-4e77-b9fd-39d7cec19a86"
	b.m.RuntimeUID = "50000000-0000-4000-8000-000000000005"
	b.m.CustodyRef = "credential://agent-session/" + b.m.RuntimeUID
	b.m.ProviderSandboxID = "sandbox-2"
	b.f.s.SandboxID = b.m.ProviderSandboxID
	b.f.commitOnApply = true
	manBatch(context.Background(), []managedCustodyMeta{a.m, b.m}, func(ctx context.Context, m managedCustodyMeta) error {
		if m.UserID == a.m.UserID {
			return a.w.one(ctx, m)
		}
		return b.w.one(ctx, m)
	})
	if a.f.applies != 1 || a.published != 0 || b.f.applies != 1 || b.published != 1 {
		t.Fatal("one ambiguous apply affected another agent")
	}
}

func TestManCustodyWriteFence(t *testing.T) {
	now := time.Now().UTC().Truncate(time.Second)
	m := manFixture(now)
	_, lease, err := manLease(m, now)
	if err != nil {
		t.Fatal("fixture lease")
	}
	old := m
	old.Version--
	rec := managedCustodyRecord{Meta: old, Evidence: managedEvidence(old)}
	scope, err := manGuestFence(rec, m, lease)
	if err != nil || scope.Version != old.Version {
		t.Fatal("custody write version not selected")
	}
	rec.Meta.RuntimeGeneration = "2"
	if _, err = manGuestFence(rec, m, lease); err == nil {
		t.Fatal("stale guest generation accepted")
	}
}

func TestManGuestScopeAndDirectEndpoints(t *testing.T) {
	if os.Geteuid() != 0 {
		t.Skip("guest publication enforces root ownership")
	}
	python, err := exec.LookPath("python3")
	if err != nil {
		t.Skip("guest Python not installed")
	}
	root := t.TempDir()
	dir := filepath.Join(root, ".re8ch")
	if os.Mkdir(dir, 0700) != nil {
		t.Fatal("guest directory")
	}
	now := time.Now().UTC().Truncate(time.Second)
	m := manFixture(now)
	lease := now.Add(5 * time.Minute)
	end := now.Add(time.Minute)
	in := manGuestInput{m.managedCustodyFence, m.RuntimeGeneration, m.PlanHash, m.SessionID, lease, filepath.Base(managedCubeLock), [2]manEndpoint{
		{manHosts[0], 443, []string{"8.8.8.8"}, end, manPolicy, manHash(nil)},
		{manHosts[2], 443, []string{"1.1.1.1"}, end, manPolicy, manHash(nil)},
	}}
	marshal := func(v any) []byte {
		t.Helper()
		b, e := json.Marshal(v)
		if e != nil {
			t.Fatal("fixture encoding")
		}
		return b
	}
	claims := base64.RawURLEncoding.EncodeToString(marshal(map[string]any{"sub": m.UserID, "session_id": m.SessionID, "exp": lease.Unix()}))
	file := managedCubeFile{agentCustodyFile: agentCustodyFile{Session: agentCustodySession{Access: "." + claims + "."}, Expires: lease, Ref: m.CustodyRef, UID: m.RuntimeUID, Tenant: m.OrganizationRef, User: m.UserID, PlanHash: m.PlanHash}, Scope: &m.managedCustodyFence, Generation: m.RuntimeGeneration}
	if os.WriteFile(filepath.Join(dir, "session.json"), marshal(file), 0600) != nil {
		t.Fatal("guest session fixture")
	}
	run := func(p manGuestInput) bool {
		cmd := exec.Command(python, "-I", "-B", "-", base64.StdEncoding.EncodeToString(marshal(p)))
		cmd.Dir = root
		cmd.Stdin = strings.NewReader(manGuest)
		return cmd.Run() == nil
	}
	lock := filepath.Join(dir, filepath.Base(managedCubeLock))
	if os.Mkdir(lock, 0700) != nil || run(in) || os.Remove(lock) != nil {
		t.Fatal("source custody lock not respected")
	}
	if !run(in) {
		t.Fatal("matching custody scope did not publish")
	}
	current := filepath.Join(dir, "tools-endpoint.json")
	first, err := os.ReadFile(current)
	if err != nil {
		t.Fatal("missing direct endpoint")
	}
	for _, name := range []string{"tools-endpoint.json", "model-endpoint.json"} {
		f, e := os.Open(filepath.Join(dir, name))
		if e != nil {
			t.Fatal(e)
		}
		ok := manPrivate(f, false)
		f.Close()
		if !ok {
			t.Fatal("endpoint not private")
		}
	}

	for _, edit := range []func(*manGuestInput){
		func(p *manGuestInput) { p.Scope.AuthorizationID = "other" },
		func(p *manGuestInput) { p.Scope.UserID = "other" },
		func(p *manGuestInput) { p.Scope.RuntimeUID = "other" },
		func(p *manGuestInput) { p.Scope.ProviderSandboxID = "other" },
		func(p *manGuestInput) { p.Scope.Version++ },
		func(p *manGuestInput) { p.Generation = "2" },
		func(p *manGuestInput) { p.Session = "other" },
		func(p *manGuestInput) { p.Lease = p.Lease.Add(time.Second) },
	} {
		bad := in
		edit(&bad)
		if run(bad) {
			t.Fatal("mismatched scope published")
		}
	}
	// Existing destinations cannot redirect publication or alias another file.
	endpoint := filepath.Join(dir, "model-endpoint.json")
	saved, e := os.ReadFile(endpoint)
	if e != nil {
		t.Fatal(e)
	}
	if os.Remove(endpoint) != nil || os.Symlink("session.json", endpoint) != nil || run(in) {
		t.Fatal("symlink endpoint accepted")
	}
	os.Remove(endpoint)
	if os.Link(filepath.Join(dir, "session.json"), endpoint) != nil || run(in) {
		t.Fatal("hardlink endpoint accepted")
	}
	os.Remove(endpoint)
	if os.WriteFile(endpoint, saved, 0600) != nil {
		t.Fatal("restore fixture")
	}
	badEndpoint := in
	badEndpoint.Endpoints[1].Host = "other.example"
	if run(badEndpoint) {
		t.Fatal("wrong endpoint host accepted")
	}
	tomb := "managed-revoked-" + manHash([]byte(m.AuthorizationID))
	if !strings.Contains(managedCubeTombScript("revoke", m), "/root/.re8ch/"+tomb) || os.Symlink("missing", filepath.Join(dir, tomb)) != nil || run(in) {
		t.Fatal("source revoked marker not respected")
	}
	last, err := os.ReadFile(current)
	if err != nil || !bytes.Equal(first, last) {
		t.Fatal("denied publication changed a direct endpoint")
	}
}

// Mirrors Kubernetes' two ordinary plus two running ephemeral containers;
// ephemeral Ready=false is expected and must not weaken ordinary readiness.
func TestManPodShape(t *testing.T) {
	p := manPins{node: "test-node", cubelet: "cubelet", images: map[string]string{}}
	for _, n := range []string{"cubelet", "network-agent", manProxy, manHelper} {
		p.images[n] = "example.test/" + n + "@sha256:" + strings.Repeat("a", 64)
	}
	fixture := func() map[string]any {
		pod := map[string]any{"metadata": map[string]any{"name": manPod, "namespace": "cube-trial", "uid": "60000000-0000-4000-8000-000000000006", "ownerReferences": []any{map[string]any{"controller": true, "apiVersion": "apps/v1", "kind": "DaemonSet", "name": "cube-recovery-node", "uid": "70000000-0000-4000-8000-000000000007"}}}, "spec": map[string]any{"nodeName": p.node}, "status": map[string]any{"phase": "Running"}}
		for _, cl := range []struct {
			sp, st string
			names  []string
			ready  bool
		}{{"containers", "containerStatuses", []string{"cubelet", "network-agent"}, true}, {"ephemeralContainers", "ephemeralContainerStatuses", []string{manProxy, manHelper}, false}} {
			var sp, st []any
			for _, n := range cl.names {
				sp = append(sp, map[string]any{"name": n, "image": p.images[n]})
				st = append(st, map[string]any{"name": n, "imageID": p.images[n], "containerID": "containerd://" + strings.Repeat("b", 64), "restartCount": 0, "ready": cl.ready, "state": map[string]any{"running": map[string]any{}}})
			}
			object(pod["spec"])[cl.sp] = sp
			object(pod["status"])[cl.st] = st
		}
		return pod
	}
	if _, e := p.podFence(fixture()); e != nil {
		t.Fatal("running ephemeral shape rejected")
	}
	cases := []func(map[string]any){
		func(x map[string]any) { object(x["spec"])["nodeName"] = "other" },
		func(x map[string]any) { object(object(x["status"])["containerStatuses"].([]any)[0])["ready"] = false },
		func(x map[string]any) {
			object(object(x["status"])["ephemeralContainerStatuses"].([]any)[0])["imageID"] = "sha256:" + strings.Repeat("c", 64)
		},
		func(x map[string]any) { object(object(x["spec"])["ephemeralContainers"].([]any)[0])["image"] = "other" },
		func(x map[string]any) {
			object(object(x["status"])["ephemeralContainerStatuses"].([]any)[0])["state"] = map[string]any{"terminated": map[string]any{}}
		},
		func(x map[string]any) { a := object(x["spec"])["containers"].([]any); a[1] = a[0] },
		func(x map[string]any) {
			a := object(x["spec"])
			a["containers"], a["ephemeralContainers"] = a["ephemeralContainers"], a["containers"]
		},
	}
	for i, edit := range cases {
		x := fixture()
		edit(x)
		if _, e := p.podFence(x); e == nil {
			t.Fatalf("accepted invalid pod %d", i)
		}
	}
}

func TestManSharedPVC(t *testing.T) {
	if os.Getenv("MAN_NETWORK_FSGROUP_CHILD") == "1" {
		path := os.Getenv("MAN_NETWORK_FSGROUP_PATH")
		s, e := manOpen(path)
		if e != nil {
			t.Fatal("fsGroup journal rejected")
		}
		defer s.close()
		if e = s.save("test", map[string]bool{"ok": true}); e != nil {
			t.Fatal(e)
		}
		if other, e := manOpen(path); e == nil {
			other.close()
			t.Fatal("concurrent controller accepted")
		}
		return
	}
	if os.Geteuid() != 0 {
		t.Skip("Linux root fsGroup fixture")
	}
	parent := t.TempDir()
	os.Chmod(filepath.Dir(parent), 0755)
	if os.Chmod(parent, 0755) != nil {
		t.Fatal("fixture")
	}
	shared := filepath.Join(parent, "shared")
	if os.Mkdir(shared, 0775) != nil || os.Chown(shared, 0, 23456) != nil || os.Chmod(shared, os.ModeSetgid|0775) != nil {
		t.Fatal("shared parent")
	}
	exe, e := os.Executable()
	if e != nil {
		t.Fatal(e)
	}
	cmd := exec.Command(exe, "-test.run=^TestManSharedPVC$", "-test.v")
	cmd.Env = append(os.Environ(), "MAN_NETWORK_FSGROUP_CHILD=1", "MAN_NETWORK_FSGROUP_PATH="+filepath.Join(shared, "private"))
	cmd.SysProcAttr = &syscall.SysProcAttr{Credential: &syscall.Credential{Uid: 12345, Gid: 23456}}
	if b, e := cmd.CombinedOutput(); e != nil {
		t.Fatalf("nonroot fsGroup: %v %s", e, b)
	}
	st, e := os.Stat(shared)
	if e != nil || st.Mode().Perm() != 0775 || st.Mode()&os.ModeSetgid == 0 {
		t.Fatal("shared parent changed")
	}
	leaf, e := os.Stat(filepath.Join(shared, "private"))
	if e != nil || leaf.Mode().Perm() != 0700 || leaf.Mode()&os.ModeSetgid != 0 {
		t.Fatalf("leaf not private: info=%v err=%v", leaf, e)
	}
}

func TestManJournalRejectsReplacement(t *testing.T) {
	parent := t.TempDir()
	if e := os.Chmod(parent, 0700); e != nil {
		t.Fatal(e)
	}
	path := filepath.Join(parent, "private")
	s, e := manOpen(path)
	if e != nil {
		t.Fatal(e)
	}
	defer s.close()
	if e = os.Rename(path, path+"-old"); e != nil {
		t.Fatal(e)
	}
	if e = os.Mkdir(path, 0700); e != nil {
		t.Fatal(e)
	}
	if s.save("record", map[string]bool{"ok": true}) == nil {
		t.Fatal("replaced leaf accepted")
	}
	if _, e = os.Stat(filepath.Join(path, "record")); !os.IsNotExist(e) {
		t.Fatal("wrote into replacement")
	}
}
func TestManJournalRejectsUnsafeLeaf(t *testing.T) {
	for _, mode := range []os.FileMode{0755, 0770, os.ModeSetgid | 0700} {
		parent := t.TempDir()
		os.Chmod(parent, 0700)
		path := filepath.Join(parent, "private")
		os.Mkdir(path, 0700)
		os.Chmod(path, mode)
		if s, e := manOpen(path); e == nil {
			s.close()
			t.Fatalf("accepted mode %v", mode)
		}
	}
	parent := t.TempDir()
	os.Chmod(parent, 0700)
	path := filepath.Join(parent, "private")
	if e := os.Symlink(parent, path); e != nil {
		t.Fatal(e)
	}
	if s, e := manOpen(path); e == nil {
		s.close()
		t.Fatal("symlink leaf accepted")
	}
}
