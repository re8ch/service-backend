package main

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"syscall"
	"time"
)

// Enable only with the separately reviewed, exact pods/exec RoleBinding and
// separately approved offline guest Python installation. This worker installs neither.
const (
	manPod    = "cube-recovery-node-27fls"
	manHelper = "restricted-egress-net-d2167f9"
	manProxy  = "restricted-egress-proxy-d2167f9"
	manDir    = "/var/lib/tenant-platform/managed-agent-network"
	manPolicy = "1151257d6ab554611f67eec555d4892c9f1907294f978b40a959107d8bffd1ca"
	manLimit  = 65536
	manTTL    = 120 * time.Second
)

// Require the reviewed three-host policy on GET as well as preview. The
// original two-host policy dfd42002663580035a950c06cc8798c68941af5083728f3ad7a80aa9af9f4fb6
// requires a separately governed migration; this controller never upgrades it.
const manConfig = `{
  "allowInternetAccess": false,
  "rules": [
    {"name":"agent-tools-https","match":{"sni":"tools.service.re8ch.com","host":"tools.service.re8ch.com","scheme":"https","port":443},"action":{"allow":true,"audit":"none"}},
    {"name":"agent-jmap-https","match":{"sni":"id.re8ch.com","host":"id.re8ch.com","scheme":"https","port":443},"action":{"allow":true,"audit":"none"}},
    {"name":"agent-model-https","match":{"sni":"litellm.service.re8ch.com","host":"litellm.service.re8ch.com","scheme":"https","port":443},"action":{"allow":true,"audit":"none"}},
    {"name":"default-deny","match":{},"action":{"allow":false,"audit":"none"}}
  ]
}`

var (
	manBad       = errors.New("restricted network lease rejected")
	manHosts     = [3]string{"tools.service.re8ch.com", "id.re8ch.com", "litellm.service.re8ch.com"}
	manID        = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$`)
	manDigest    = regexp.MustCompile(`^[a-f0-9]{64}$`)
	manImage     = regexp.MustCompile(`^[a-z0-9][a-z0-9./:_-]*@sha256:[a-f0-9]{64}$`)
	manContainer = regexp.MustCompile(`^[a-z0-9-]+://[a-f0-9]{64}$`)
)

func manHash(b []byte) string { return fmt.Sprintf("%x", sha256.Sum256(b)) }

func manDecode(r io.Reader, limit int64, dst any) error {
	b, err := io.ReadAll(io.LimitReader(r, limit+1))
	if err != nil || int64(len(b)) > limit {
		return manBad
	}
	d := json.NewDecoder(bytes.NewReader(b))
	d.DisallowUnknownFields()
	if d.Decode(dst) != nil || d.Decode(new(any)) != io.EOF {
		return manBad
	}
	return nil
}

func manList(ctx context.Context) ([]managedCustodyMeta, error) {
	key := os.Getenv("MANAGED_ADMIN_AGENT_SERVICE_ROLE_KEY")
	if key == "" {
		return nil, manBad
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, "http://supabase-identity-rest-ro.supabase-identity.svc:3000/rpc/managed_admin_agent_network_leases", strings.NewReader("{}"))
	if err != nil {
		return nil, manBad
	}
	req.Header.Set("Authorization", "Bearer "+key)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept-Profile", "api")
	req.Header.Set("Content-Profile", "api")
	client := http.Client{Timeout: 5 * time.Second, Transport: &http.Transport{DisableKeepAlives: true}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return nil, manBad
	}
	defer resp.Body.Close()
	var rows []managedCustodyMeta
	if resp.StatusCode != http.StatusOK || manDecode(resp.Body, 131072, &rows) != nil || rows == nil || len(rows) > 50 {
		return nil, manBad
	}
	return rows, nil
}

func manLease(m managedCustodyMeta, now time.Time) (agentCustodyTarget, time.Time, error) {
	t := agentCustodyTarget{UserID: m.UserID, UID: m.RuntimeUID, SandboxID: m.ProviderSandboxID, Email: m.ExpectedEmail, Tenant: m.OrganizationRef, Managed: m.AgentManaged, LoginMethod: m.LoginMethod, Action: "authorize"}
	lease, e1 := time.Parse(time.RFC3339Nano, m.LeaseUntil)
	end, e2 := time.Parse(time.RFC3339Nano, m.ExpiresAt)
	grant, e3 := time.Parse(time.RFC3339Nano, m.GrantExpiresAt)
	gen, e4 := strconv.ParseUint(m.RuntimeGeneration, 10, 63)
	if e1 != nil || e2 != nil || e3 != nil || e4 != nil || gen == 0 || strconv.FormatUint(gen, 10) != m.RuntimeGeneration ||
		!lease.After(now) || !lease.Equal(end) || lease.After(grant) || lease.After(now.Add(time.Hour)) || grant.After(now.Add(24*time.Hour)) ||
		(m.State != "sealed" && m.State != "refreshing") || !managedCustodyTargetMatches(m, t) || m.LoginStarted == nil || !*m.LoginStarted ||
		!organizationUser.MatchString(t.UID) || !organizationUser.MatchString(m.SessionID) || !manDigest.MatchString(m.PlanHash) || t.Email == "" || !manID.MatchString(t.SandboxID) {
		return t, time.Time{}, manBad
	}
	return t, lease, nil
}

func manPermit(ctx context.Context, m managedCustodyMeta) (managedCustodyMeta, error) {
	return managedCustodyPermitHTTP(ctx, "authorize-status", m)
}

type manFence struct {
	Node, Pod, Controller, Cubelet string
	Restarts                       int64
}

type manPins struct {
	node, cubelet string
	images        map[string]string
}

func manLoadPins() (manPins, error) {
	cubelet := os.Getenv("MANAGED_AGENT_NETWORK_CUBELET_CONTAINER")
	network := os.Getenv("MANAGED_AGENT_NETWORK_NET_CONTAINER")
	p := manPins{os.Getenv("MANAGED_AGENT_NETWORK_NODE_NAME"), cubelet, map[string]string{
		cubelet:   os.Getenv("MANAGED_AGENT_NETWORK_CUBELET_IMAGE"),
		network:   os.Getenv("MANAGED_AGENT_NETWORK_IMAGE"),
		manProxy:  os.Getenv("MANAGED_AGENT_NETWORK_PROXY_IMAGE"),
		manHelper: os.Getenv("MANAGED_AGENT_NETWORK_HELPER_IMAGE"),
	}}
	if !kubernetesName.MatchString(p.node) || !kubernetesName.MatchString(cubelet) || !kubernetesName.MatchString(network) || len(p.images) != 4 {
		return p, manBad
	}
	for _, image := range p.images {
		if !manImage.MatchString(image) {
			return p, manBad
		}
	}
	return p, nil
}

func (p manPins) guard(ctx context.Context, t agentCustodyTarget, m managedCustodyMeta) (manFence, error) {
	var f manFence
	b, err := agentCustodyValidateTarget(ctx, t)
	if err != nil {
		return f, manBad
	}
	tsi, err := agentCustodyKube(ctx, "GET", "/apis/tenancy.re8ch.com/v1alpha1/namespaces/re8ch-default/tenantserviceinstances/"+b.Name, nil)
	meta := object(tsi["metadata"])
	if err != nil || asString(meta, "uid") != t.UID || fmt.Sprint(meta["generation"]) != m.RuntimeGeneration || meta["deletionTimestamp"] != nil ||
		asString(object(object(tsi["status"])["access"]), "providerSandboxId") != t.SandboxID || !sandboxAccessReady(tsi) || cubeCustodyControl(ctx, t, false) != nil {
		return f, manBad
	}
	pod, err := agentCustodyKube(ctx, "GET", "/api/v1/namespaces/cube-trial/pods/"+manPod, nil)
	if err != nil {
		return f, manBad
	}
	return p.podFence(pod)
}
func (p manPins) podFence(pod map[string]any) (manFence, error) {
	var f manFence
	meta, spec, status := object(pod["metadata"]), object(pod["spec"]), object(pod["status"])
	hn, has := spec["hostNetwork"]
	if asString(spec, "nodeName") != p.node || (has && hn != false) || asString(meta, "name") != manPod || asString(meta, "namespace") != "cube-trial" || meta["deletionTimestamp"] != nil || asString(status, "phase") != "Running" {
		return f, manBad
	}
	f.Node, f.Pod = p.node, asString(meta, "uid")
	owners, _ := meta["ownerReferences"].([]any)
	for _, item := range owners {
		o := object(item)
		if o["controller"] != true {
			continue
		}
		uid := asString(o, "uid")
		if f.Controller != "" || !organizationUser.MatchString(uid) || o["apiVersion"] != "apps/v1" || o["kind"] != "DaemonSet" || o["name"] != "cube-recovery-node" {
			return f, manBad
		}
		f.Controller = uid
	}
	for _, class := range []struct {
		spec, status string
		ephemeral    bool
	}{{"containers", "containerStatuses", false}, {"ephemeralContainers", "ephemeralContainerStatuses", true}} {
		for i, key := range []string{class.spec, class.status} {
			source := spec
			if i == 1 {
				source = status
			}
			rows, _ := source[key].([]any)
			if len(rows) != 2 {
				return f, manBad
			}
			seen := map[string]bool{}
			for _, item := range rows {
				c := object(item)
				name := asString(c, "name")
				pin, ok := p.images[name]
				ephemeral := name == manProxy || name == manHelper
				if !ok || seen[name] || ephemeral != class.ephemeral {
					return f, manBad
				}
				seen[name] = true
				if i == 0 {
					if asString(c, "image") != pin {
						return f, manBad
					}
					continue
				}
				_, digest, _ := strings.Cut(pin, "@")
				id := asString(c, "imageID")
				state := object(c["state"])
				restarts, e := strconv.ParseInt(fmt.Sprint(c["restartCount"]), 10, 64)
				if (id != digest && !strings.HasSuffix(id, "@"+digest)) || (!class.ephemeral && c["ready"] != true) || state["running"] == nil || state["waiting"] != nil || state["terminated"] != nil || !manContainer.MatchString(asString(c, "containerID")) || e != nil || restarts < 0 {
					return f, manBad
				}
				if name == p.cubelet {
					f.Cubelet = asString(c, "containerID")
					f.Restarts = restarts
				}
			}
		}
	}

	if !organizationUser.MatchString(f.Pod) || f.Controller == "" || !manContainer.MatchString(f.Cubelet) {
		return f, manBad
	}
	return f, nil
}

// Native wire DTOs (CubeSandbox network-agent service, Apache-2.0).
// GET deliberately does not embed any apply-only fields.
type manGetRequest struct {
	SandboxID string `json:"sandboxID,omitempty"`
}
type manGetReply struct {
	ResolvedHosts       map[string][]string `json:"resolvedHosts,omitempty"`
	ResolutionHash      string              `json:"resolutionHash,omitempty"`
	ResolvedPublicIPs   []string            `json:"resolvedPublicIPs,omitempty"`
	ResolutionExpiresAt string              `json:"resolutionExpiresAt,omitempty"`
	PolicyHash          string              `json:"policyHash,omitempty"`
	ProposedPolicyHash  string              `json:"proposedPolicyHash,omitempty"`
	RestrictedHTTPS     bool                `json:"restrictedHTTPS"`
	SandboxID           string              `json:"sandboxID,omitempty"`
	NetworkHandle       string              `json:"networkHandle,omitempty"`
	Interfaces          []manInterface      `json:"interfaces,omitempty"`
	Routes              []manRoute          `json:"routes,omitempty"`
	ARPNeighbors        []manARP            `json:"arpNeighbors,omitempty"`
	PortMappings        []manPort           `json:"portMappings,omitempty"`
	PersistMetadata     map[string]string   `json:"persistMetadata,omitempty"`
}
type manInterface struct {
	Name    string   `json:"name,omitempty"`
	MAC     string   `json:"mac,omitempty"`
	MTU     int32    `json:"mtu,omitempty"`
	IPs     []string `json:"ips,omitempty"`
	Gateway string   `json:"gateway,omitempty"`
}
type manRoute struct {
	Destination string `json:"destination,omitempty"`
	Gateway     string `json:"gateway,omitempty"`
	Device      string `json:"device,omitempty"`
}
type manARP struct {
	IP     string `json:"ip,omitempty"`
	MAC    string `json:"mac,omitempty"`
	Device string `json:"device,omitempty"`
}
type manPort struct {
	Protocol      string `json:"protocol,omitempty"`
	HostIP        string `json:"hostIP,omitempty"`
	HostPort      int32  `json:"hostPort,omitempty"`
	ContainerPort int32  `json:"containerPort,omitempty"`
}
type manReconcileReply struct {
	manGetReply
	Converged bool `json:"converged,omitempty"`
}
type manReconcileRequest struct {
	ExpectedResolutionHash string          `json:"expectedResolutionHash,omitempty"`
	ExpectedPolicyHash     string          `json:"expectedPolicyHash,omitempty"`
	DryRun                 bool            `json:"dryRun,omitempty"`
	SandboxID              string          `json:"sandboxID,omitempty"`
	NetworkHandle          string          `json:"networkHandle,omitempty"`
	IdempotencyKey         string          `json:"idempotencyKey,omitempty"`
	CubeNetworkConfig      json.RawMessage `json:"cubeNetworkConfig,omitempty"`
}

type manIntent struct {
	Auth, Session, Runtime, User, Provider, Generation, Handle, Before, Key string
	Version                                                                 int64
	Fence                                                                   manFence
	Pending                                                                 bool
	Proposal                                                                manProposal
	PriorUntil, CommittedUntil                                              time.Time
}
type manProposal struct {
	Policy, Resolution string
	Hosts              map[string][]string
}
type manNative interface {
	get(context.Context, string) (manGetReply, error)
	plan(context.Context, manIntent) (manReconcileReply, error)
	apply(context.Context, manIntent) error
}

type manKubectl struct{}

func manCall(ctx context.Context, reconcile bool, in, out any) error {
	body, err := json.Marshal(in)
	if err != nil {
		return manBad
	}
	route := "get"
	if reconcile {
		route = "reconcile"
	}
	ctx, cancel := context.WithTimeout(ctx, 10*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "/usr/local/bin/kubectl", "exec", "-i", "-n", "cube-trial", manPod, "-c", manProxy, "--", "curl", "-q", "--noproxy", "*", "-fsS", "--max-time", "8", "-H", "Content-Type:application/json", "-X", "POST", "http://127.0.0.1:19090/v1/network/"+route, "--data-binary", "@-")
	cmd.Stdin = bytes.NewReader(body)
	// A file-valued HOME makes kubectl fail before in-cluster auth fallback.
	cmd.Env = []string{"PATH=/usr/local/bin:/usr/bin:/bin", "HOME=/"}
	for _, name := range []string{"KUBERNETES_SERVICE_HOST", "KUBERNETES_SERVICE_PORT", "KUBERNETES_SERVICE_PORT_HTTPS"} {
		if value, ok := os.LookupEnv(name); ok {
			cmd.Env = append(cmd.Env, name+"="+value)
		}
	}
	pipe, err := cmd.StdoutPipe()
	if err != nil {
		return manBad
	}
	defer pipe.Close()
	if cmd.Start() != nil {
		return manBad
	}
	decodeErr := manDecode(pipe, manLimit, out)
	if decodeErr != nil {
		cancel()
	}
	if cmd.Wait() != nil || decodeErr != nil || ctx.Err() != nil {
		return manBad
	}
	return nil
}

func (manKubectl) get(ctx context.Context, sandbox string) (manGetReply, error) {
	var out manGetReply
	err := manCall(ctx, false, manGetRequest{SandboxID: sandbox}, &out)
	return out, err
}

func manRequest(j manIntent, dry bool) manReconcileRequest {
	r := manReconcileRequest{ExpectedPolicyHash: j.Before, DryRun: dry, SandboxID: j.Provider, NetworkHandle: j.Handle, IdempotencyKey: j.Key, CubeNetworkConfig: json.RawMessage(manConfig)}
	if !dry {
		r.ExpectedResolutionHash = j.Proposal.Resolution
	}
	return r
}

func (manKubectl) plan(ctx context.Context, j manIntent) (manReconcileReply, error) {
	var out manReconcileReply
	err := manCall(ctx, true, manRequest(j, true), &out)
	return out, err
}

func (manKubectl) apply(ctx context.Context, j manIntent) error {
	var out manReconcileReply
	if manCall(ctx, true, manRequest(j, false), &out) != nil || !out.Converged {
		return manBad
	}
	return nil
}

var manNonPublic = func() []netip.Prefix {
	var out []netip.Prefix
	for _, s := range strings.Fields("0.0.0.0/8 100.64.0.0/10 192.0.0.0/24 192.0.2.0/24 192.88.99.0/24 198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 240.0.0.0/4") {
		out = append(out, netip.MustParsePrefix(s))
	}
	return out
}()

func manPublic(s string) bool {
	a, err := netip.ParseAddr(s)
	if err != nil || !a.Is4() || a.String() != s || !a.IsGlobalUnicast() || a.IsPrivate() {
		return false
	}
	for _, p := range manNonPublic {
		if p.Contains(a) {
			return false
		}
	}
	return true
}

func manValidateHosts(hosts map[string][]string) bool {
	if len(hosts) != len(manHosts) {
		return false
	}
	for _, h := range manHosts {
		ips := hosts[h]
		if len(ips) == 0 || len(ips) > 64 {
			return false
		}
		seen := make(map[string]bool, len(ips))
		for _, ip := range ips {
			if !manPublic(ip) || seen[ip] {
				return false
			}
			seen[ip] = true
		}
	}
	return true
}

// Resolution hashes are opaque native commitments, not locally reconstructed
// hashes. ResolvedPublicIPs and topology are not publication evidence.
func manExpiry(s manGetReply, now time.Time) (time.Time, error) {
	var until time.Time
	if s.ResolutionExpiresAt != "" {
		var err error
		until, err = time.Parse(time.RFC3339Nano, s.ResolutionExpiresAt)
		if err != nil || until.IsZero() || until.After(now.Add(manTTL)) {
			return time.Time{}, manBad
		}
	}
	if len(s.ResolvedHosts) == 0 && s.ResolutionHash == "" && !until.After(now) {
		return until, nil
	}
	if until.IsZero() || !manDigest.MatchString(s.ResolutionHash) || !manValidateHosts(s.ResolvedHosts) {
		return time.Time{}, manBad
	}
	return until, nil
}

func manPreview(s manReconcileReply, j manIntent, now time.Time) (manProposal, error) {
	if !s.RestrictedHTTPS || s.SandboxID != j.Provider || s.NetworkHandle != j.Handle || s.ProposedPolicyHash != manPolicy ||
		(s.PolicyHash != "" && s.PolicyHash != j.Before) || !manDigest.MatchString(s.ResolutionHash) || (s.ResolvedHosts != nil && !manValidateHosts(s.ResolvedHosts)) {
		return manProposal{}, manBad
	}
	if s.ResolutionExpiresAt != "" {
		until, err := time.Parse(time.RFC3339Nano, s.ResolutionExpiresAt)
		if err != nil || !until.After(now) || until.After(now.Add(manTTL)) {
			return manProposal{}, manBad
		}
	}
	return manProposal{s.ProposedPolicyHash, s.ResolutionHash, s.ResolvedHosts}, nil
}

func manCommitted(s manGetReply, j manIntent, now time.Time) (time.Time, error) {
	until, err := manExpiry(s, now)
	if err != nil || !s.RestrictedHTTPS || s.SandboxID != j.Provider || s.NetworkHandle != j.Handle ||
		s.PolicyHash != manPolicy || s.PolicyHash != j.Proposal.Policy || s.ResolutionHash != j.Proposal.Resolution ||
		!manDigest.MatchString(j.Proposal.Resolution) || !until.After(now) || !until.After(j.PriorUntil) ||
		(j.Proposal.Hosts != nil && !reflect.DeepEqual(s.ResolvedHosts, j.Proposal.Hosts)) {
		return time.Time{}, manBad
	}
	return until, nil
}

// Private local Linux filesystem. Flock the directory inode, not a replaceable
// lock file. The directory must not be replaced or reset between restarts.
type manStore struct {
	dir, parent *os.File
	root        *os.Root
	mu          sync.Mutex
}

func manPrivate(f *os.File, dir bool) bool {
	i, e := f.Stat()
	if e != nil {
		return false
	}
	st, ok := i.Sys().(*syscall.Stat_t)
	if !ok || st.Uid != uint32(os.Geteuid()) || i.Mode()&(os.ModeSetuid|os.ModeSetgid|os.ModeSticky) != 0 {
		return false
	}
	if dir {
		return i.IsDir() && i.Mode().Perm() == 0700
	}
	return i.Mode().IsRegular() && i.Mode().Perm() == 0600 && st.Nlink == 1
}

// A root-owned fsGroup parent is shared, never chmodded. Its inode lock fences
// all cooperating replicas; only the worker-owned leaf and files are private.
func manTrustedParent(f *os.File) bool {
	if manPrivate(f, true) {
		return true
	}
	i, e := f.Stat()
	if e != nil {
		return false
	}
	st, ok := i.Sys().(*syscall.Stat_t)
	if !ok || !i.IsDir() || st.Uid != 0 || i.Mode()&os.ModeSetgid == 0 || i.Mode()&(os.ModeSetuid|os.ModeSticky) != 0 || (i.Mode().Perm() != 0775 && i.Mode().Perm() != 0770) {
		return false
	}
	groups, _ := os.Getgroups()
	groups = append(groups, os.Getegid())
	for _, g := range groups {
		if uint32(g) == st.Gid {
			return true
		}
	}
	return false
}
func manOpen(path string) (out *manStore, err error) {
	path, e := filepath.Abs(path)
	if e != nil {
		return nil, manBad
	}
	parent, e := filepath.EvalSymlinks(filepath.Dir(path))
	if e != nil {
		return nil, manBad
	}
	path = filepath.Join(parent, filepath.Base(path))
	p, e := os.OpenFile(parent, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_DIRECTORY, 0)
	if e != nil {
		return nil, manBad
	}
	s := &manStore{parent: p}
	defer func() {
		if out == nil {
			s.close()
		}
	}()
	if !manTrustedParent(p) || syscall.Flock(int(p.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
		return nil, manBad
	}
	pr, e := os.OpenRoot(parent)
	if e != nil {
		return nil, manBad
	}
	defer pr.Close()
	created := false
	if e = pr.Mkdir(filepath.Base(path), 0700); e == nil {
		created = true
	} else if !os.IsExist(e) {
		return nil, manBad
	}
	s.dir, e = os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_DIRECTORY, 0)
	if e != nil {
		return nil, manBad
	}
	// Clear inherited setgid only on the newly created private leaf.
	if created {
		if e = s.dir.Chmod(0700); e != nil {
			return nil, manBad
		}
	}
	s.root, e = os.OpenRoot(path)
	if e != nil || !manPrivate(s.dir, true) || syscall.Flock(int(s.dir.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil || p.Sync() != nil || !s.valid() {
		return nil, manBad
	}
	return s, nil
}
func (s *manStore) close() {
	if s.root != nil {
		s.root.Close()
	}
	if s.dir != nil {
		s.dir.Close()
	}
	if s.parent != nil {
		s.parent.Close()
	}
}
func (s *manStore) valid() bool {
	if !manPrivate(s.dir, true) || !manTrustedParent(s.parent) {
		return false
	}
	a, e := s.dir.Stat()
	if e != nil {
		return false
	}
	b, e := os.Lstat(s.dir.Name())
	if e != nil || !os.SameFile(a, b) {
		return false
	}
	f, e := s.root.OpenFile(".", os.O_RDONLY|syscall.O_DIRECTORY, 0)
	if e != nil {
		return false
	}
	defer f.Close()
	b, e = f.Stat()
	return e == nil && os.SameFile(a, b)
}
func (s *manStore) read(name string, v any) (bool, error) {
	if filepath.Base(name) != name || !s.valid() {
		return false, manBad
	}
	f, e := s.root.OpenFile(name, os.O_RDONLY|syscall.O_NONBLOCK|syscall.O_NOFOLLOW, 0)
	if os.IsNotExist(e) {
		return false, nil
	}
	if e != nil {
		return false, manBad
	}
	defer f.Close()
	if !manPrivate(f, false) || manDecode(f, 8192, v) != nil || !s.valid() {
		return false, manBad
	}
	return true, nil
}
func (s *manStore) save(name string, v any) error {
	if filepath.Base(name) != name || !s.valid() {
		return manBad
	}
	var nonce [16]byte
	if _, e := rand.Read(nonce[:]); e != nil {
		return manBad
	}
	tmp := ".stage-" + hex.EncodeToString(nonce[:])
	f, e := s.root.OpenFile(tmp, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if e != nil {
		return manBad
	}
	defer s.root.Remove(tmp)
	e = json.NewEncoder(f).Encode(v)
	if e == nil {
		e = f.Sync()
	}
	private := manPrivate(f, false)
	if f.Close() != nil || e != nil || !private || !s.valid() || s.root.Rename(tmp, name) != nil || s.dir.Sync() != nil || !s.valid() {
		return manBad
	}
	return nil
}

func (s *manStore) pin(f manFence) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	var old manFence
	ok, err := s.read("node", &old)
	if err != nil || (ok && old != f) {
		return manBad
	}
	if !ok {
		return s.save("node", f)
	}
	return nil
}

type manEndpoint struct {
	Host       string    `json:"hostname"`
	Port       int       `json:"port"`
	IPs        []string  `json:"addresses"`
	Until      time.Time `json:"expiresAt"`
	Policy     string    `json:"policyHash"`
	Resolution string    `json:"resolutionHash"`
}

type manEngine struct {
	store   *manStore
	native  manNative
	now     func() time.Time
	permit  func(context.Context, managedCustodyMeta) (managedCustodyMeta, error)
	guard   func(context.Context, agentCustodyTarget, managedCustodyMeta) (manFence, error)
	publish func(context.Context, managedCustodyMeta, [2]manEndpoint) error
}

func (w manEngine) one(ctx context.Context, m managedCustodyMeta) error {
	t, lease, err := manLease(m, w.now())
	if err != nil || ctx.Err() != nil {
		return manBad
	}
	check := func() (manFence, error) {
		f, err := w.guard(ctx, t, m)
		if err != nil || w.store.pin(f) != nil {
			return manFence{}, manBad
		}
		p, err := w.permit(ctx, m)
		if err != nil || !reflect.DeepEqual(m, p) || !lease.After(w.now()) || ctx.Err() != nil {
			return manFence{}, manBad
		}
		return f, nil
	}
	f, err := check()
	if err != nil {
		return manBad
	}
	s, err := w.native.get(ctx, t.SandboxID)
	if err != nil || !s.RestrictedHTTPS || s.SandboxID != t.SandboxID || s.PolicyHash != manPolicy || !manID.MatchString(s.NetworkHandle) {
		return manBad
	}
	prior, err := manExpiry(s, w.now())
	if err != nil {
		return manBad
	}
	name := "runtime-" + manHash([]byte(t.UID))
	var j manIntent
	found, err := w.store.read(name, &j)
	if err != nil || (found && (j.Runtime != t.UID || j.Generation != m.RuntimeGeneration || j.User != t.UserID || j.Provider != t.SandboxID || j.Handle != s.NetworkHandle || j.Fence != f || j.Before != manPolicy)) {
		return manBad
	}
	if !found || !j.Pending {
		if j.CommittedUntil.After(prior) {
			prior = j.CommittedUntil
		}
		var key [16]byte
		if _, err := rand.Read(key[:]); err != nil {
			return manBad
		}
		j = manIntent{Auth: m.AuthorizationID, Session: m.SessionID, Version: m.Version, Runtime: t.UID, User: t.UserID, Provider: t.SandboxID, Generation: m.RuntimeGeneration, Handle: s.NetworkHandle, Before: s.PolicyHash, Key: hex.EncodeToString(key[:]), Fence: f, Pending: true, PriorUntil: prior}
		if !lease.After(w.now()) || ctx.Err() != nil {
			return manBad
		}
		preview, err := w.native.plan(ctx, j)
		if err != nil {
			return manBad
		}
		j.Proposal, err = manPreview(preview, j, w.now())
		if err != nil {
			return manBad
		}
		if _, err := check(); err != nil || w.store.save(name, j) != nil {
			return manBad
		}
		if !lease.After(w.now()) || ctx.Err() != nil {
			// No request was sent. Retain the binding, not an unknown operation.
			j.Pending, j.CommittedUntil = false, prior
			_ = w.store.save(name, j)
			return manBad
		}
		_ = w.native.apply(ctx, j)
		s, err = w.native.get(ctx, t.SandboxID)
		if err != nil {
			return manBad
		}
	}
	// Both the immediate and restart paths use persisted GET evidence. An
	// unchanged pre-apply expiry is not evidence of a renewal of the same DNS set.
	until, err := manCommitted(s, j, w.now())
	if err != nil {
		return manBad
	}
	j.Pending, j.CommittedUntil = false, until
	if w.store.save(name, j) != nil || j.Auth != m.AuthorizationID || j.Version != m.Version || j.Session != m.SessionID {
		return manBad
	}
	if _, err = check(); err != nil {
		return manBad
	}
	if until, err = manCommitted(s, j, w.now()); err != nil {
		return manBad
	}
	if lease.Before(until) {
		until = lease
	}
	until = until.UTC().Truncate(time.Microsecond)
	if !until.After(w.now()) {
		return manBad
	}
	var endpoints [2]manEndpoint
	for i, h := range [2]string{manHosts[0], manHosts[2]} {
		endpoints[i] = manEndpoint{h, 443, s.ResolvedHosts[h], until, s.PolicyHash, s.ResolutionHash}
	}
	if w.publish(ctx, m, endpoints) != nil {
		return manBad
	}
	reportManagedAgentModel(ctx, m)
	return nil
}

// SQL completion advances the row version after the guest file is written.
// Bind the exact guest version to the custody record's write fence, not to an
// assumed SQL version offset (recovery and refresh also advance versions).
func manGuestFence(rec managedCustodyRecord, m managedCustodyMeta, lease time.Time) (managedCustodyFence, error) {
	old := rec.Meta
	exp, err := time.Parse(time.RFC3339Nano, rec.Evidence.ExpiresAt)
	if err != nil || !exp.Equal(lease) || rec.Evidence.State != "sealed" || rec.Evidence.SessionID != m.SessionID ||
		old.AuthorizationID != m.AuthorizationID || old.UserID != m.UserID || old.RuntimeUID != m.RuntimeUID ||
		old.ProviderSandboxID != m.ProviderSandboxID || old.CustodyRef != m.CustodyRef || old.PlanHash != m.PlanHash ||
		old.RuntimeGeneration != m.RuntimeGeneration || old.Version < 1 || old.Version > m.Version {
		return managedCustodyFence{}, manBad
	}
	return old.managedCustodyFence, nil
}

type manGuestInput struct {
	Scope      managedCustodyFence `json:"scope"`
	Generation string              `json:"generation"`
	Plan       string              `json:"plan"`
	Session    string              `json:"sessionId"`
	Lease      time.Time           `json:"lease"`
	Lock       string              `json:"lock"`
	Endpoints  [2]manEndpoint      `json:"endpoints"`
}

// The fixed program runs with the custody transport's /root working directory.
// Uses the existing direct endpoint consumer contract and custody scope lock.
// Each file rename is atomic; the pair is not. Consumers reject expired entries.
const manGuest = `
import base64, datetime, hashlib, ipaddress, json, os, re, stat, sys, tempfile
os.umask(0o077)
def need(ok):
 if not ok: raise ValueError()
def directory(path):
 fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
 s=os.fstat(fd); need(s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o700)
 return fd
def regular(path,limit):
 fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
 with os.fdopen(fd,'rb') as f:
  s=os.fstat(fd); need(s.st_uid==0 and stat.S_IMODE(s.st_mode)==0o600 and stat.S_ISREG(s.st_mode) and s.st_nlink==1 and s.st_size<=limit)
  b=f.read(limit+1); need(len(b)<=limit); return json.loads(b)
def write(f,value):
 with f:
  f.write(json.dumps(value,separators=(',',':'),allow_nan=False).encode()); f.flush(); os.fsync(f.fileno())
def stamp(s):
 t=datetime.datetime.fromisoformat(s.replace('Z','+00:00')); need(t.utcoffset() is not None); return t
def now(): return datetime.datetime.now(datetime.timezone.utc)
need(os.geteuid()==0)
a=json.loads(base64.b64decode(sys.argv[1],validate=True)); scope=a['scope']; lease=stamp(a['lease'])
tomb='managed-revoked-'+hashlib.sha256(scope['authorizationId'].encode()).hexdigest()
root=directory('.re8ch'); os.fchdir(root)
lock=a['lock']; need(lock=='managed-session.lock'); os.mkdir(lock,0o700)
try:
 def check():
  need(now()<lease)
  need(not os.path.lexists(tomb) and not os.path.lexists('session.managed-pending'))
  f=regular('session.json',48000)
  need(f['managedScope']==scope and f['managedRuntimeGeneration']==a['generation'] and f['planHash']==a['plan'])
  need(f['runtimeUID']==scope['runtimeUID'] and f['userId']==scope['userId'] and f['custodyRef']==scope['custodyRef'] and f['organizationRef']=='re8ch')
  payload=f['session']['access_token'].split('.')[1]
  claims=json.loads(base64.urlsafe_b64decode(payload+'='*(-len(payload)%4)))
  need(claims['sub']==scope['userId'] and claims['session_id']==a['sessionId'])
  need(stamp(f['expiresAt'])==lease and datetime.datetime.fromtimestamp(claims['exp'],datetime.timezone.utc)>=lease)
 check()
 if a.get('archiveLegacy') is True:
  name='tools-endpoint.json'
  if os.path.lexists(name):
   fd=os.open(name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
   with os.fdopen(fd,'rb') as f:
    st=os.fstat(fd); need(st.st_uid==0 and stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size<=4096)
    mode=stat.S_IMODE(st.st_mode); need(mode in (0o600,0o644)); raw=f.read(4097); need(len(raw)<=4096)
   if mode==0o644:
    v=json.loads(raw); need(set(v)=={'hostname','port','addresses','expiresAt','policyHash','resolutionHash'})
    need(v['hostname']=='tools.service.re8ch.com' and v['port']==443 and stamp(v['expiresAt'])<=now())
    need(v['policyHash'] in ('dfd42002663580035a950c06cc8798c68941af5083728f3ad7a80aa9af9f4fb6','916556771b6ca6ae0bb86a5ac0ed0feecc6dd4612a811ab70c0a9ba963a2a899') and re.fullmatch('[a-f0-9]{64}',v['resolutionHash']))
    need(isinstance(v['addresses'],list) and 0<len(v['addresses'])<=64)
    for value in v['addresses']:
     ip=ipaddress.ip_address(value);need(ip.version==4 and ip.is_global and str(ip)==value)
    sha=hashlib.sha256(raw).hexdigest(); archive='tools-endpoint.legacy-0644-'+sha+'.json'
    if os.path.lexists(archive):
     fd=os.open(archive,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
     with os.fdopen(fd,'rb') as f:
      saved=os.fstat(fd);need(saved.st_uid==0 and stat.S_IMODE(saved.st_mode)==0o600 and stat.S_ISREG(saved.st_mode) and saved.st_nlink==1 and saved.st_size<=4096 and f.read(4097)==raw)
    else:
     fd=os.open(archive,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
     with os.fdopen(fd,'wb') as f:f.write(raw);f.flush();os.fsync(f.fileno())
     os.fsync(root)
    check(); current=os.stat(name,follow_symlinks=False)
    need(current.st_ino==st.st_ino and current.st_dev==st.st_dev and current.st_size==st.st_size and current.st_mtime_ns==st.st_mtime_ns)
    os.unlink(name);os.fsync(root)
  sys.exit(0)
 ep=a['endpoints']; need(len(ep)==2 and ep[0]['expiresAt']==ep[1]['expiresAt']); end=stamp(ep[0]['expiresAt'])
 for item,host in zip(ep,('tools.service.re8ch.com','litellm.service.re8ch.com')):
  need(item['hostname']==host and item['port']==443 and item['policyHash']=='1151257d6ab554611f67eec555d4892c9f1907294f978b40a959107d8bffd1ca')
  need(re.fullmatch('[a-f0-9]{64}',item['resolutionHash']) and item['resolutionHash']==ep[0]['resolutionHash'])
  ips=item['addresses']; need(0<len(ips)<=64 and len(set(ips))==len(ips))
  for value in ips:
   ip=ipaddress.ip_address(value); need(ip.version==4 and ip.is_global and str(ip)==value)

 def fresh(): need(now()<end<=lease and end-now()<=datetime.timedelta(seconds=120))
 check(); fresh()
 # Each consumer file is atomically replaced under the custody scope lock.
 # The pair is deliberately not claimed atomic: readers must fail closed on
 # expiry/scope mismatch during the short interval between replacements.
 names=('tools-endpoint.json','model-endpoint.json'); staged=[]
 try:
  for name,value in zip(names,ep):
   if os.path.lexists(name): regular(name,4096)
   fd,temp=tempfile.mkstemp(prefix='.endpoint-',dir='.')
   staged.append(temp); write(os.fdopen(fd,'wb'),value)
  for name,temp in zip(names,staged):
   check(); fresh(); os.replace(temp,name); os.fsync(root)
 finally:
  for temp in staged:
   if os.path.lexists(temp): os.unlink(temp)

finally:
 os.fchdir(root); os.rmdir(lock); os.close(root)
`

func manPublish(ctx context.Context, m managedCustodyMeta, ep [2]manEndpoint) error {
	_, lease, err := manLease(m, time.Now())
	if err != nil {
		return manBad
	}
	_, rec, err := managedCustodyRead(ctx, "/api/v1/namespaces/re8ch-default/configmaps/managed-admin-session-"+m.RuntimeUID)
	if err != nil {
		return manBad
	}
	scope, err := manGuestFence(rec, m, lease)
	if err != nil {
		return manBad
	}
	body, err := json.Marshal(manGuestInput{scope, m.RuntimeGeneration, m.PlanHash, m.SessionID, lease, filepath.Base(managedCubeLock), ep})
	if err != nil {
		return manBad
	}
	// The permit is read-only; it is not a transaction with the guest write.
	// Recheck immediately before dispatch; the guest also checks the lock,
	// tombstone, exact custody scope and lease at its publication point.
	p, err := manPermit(ctx, m)
	if err != nil || !reflect.DeepEqual(p, m) || !ep[0].Until.After(time.Now()) || ctx.Err() != nil {
		return manBad
	}
	arg := base64.StdEncoding.EncodeToString(body)
	if cubeCustodyCommand(ctx, "/sandbox/"+url.PathEscape(m.ProviderSandboxID)+"/49983", "exec /usr/bin/python3 -I -B - "+arg+" >/dev/null 2>&1 <<'PY'\n"+manGuest+"\nPY") != nil {
		return manBad
	}
	return nil
}

func manBatch(ctx context.Context, rows []managedCustodyMeta, one func(context.Context, managedCustodyMeta) error) {
	if len(rows) > 50 {
		return
	}
	counts := make(map[string]int)
	for _, m := range rows {
		counts["r:"+m.RuntimeUID]++
		counts["p:"+m.ProviderSandboxID]++
		counts["u:"+m.UserID]++
	}
	var wg sync.WaitGroup
	for _, m := range rows {
		if counts["r:"+m.RuntimeUID] != 1 || counts["p:"+m.ProviderSandboxID] != 1 || counts["u:"+m.UserID] != 1 {
			continue
		}
		wg.Add(1)
		go func(m managedCustodyMeta) { defer wg.Done(); _ = one(ctx, m) }(m)
	}
	wg.Wait()
}

func startManagedAgentNetwork(ctx context.Context) {
	if os.Getenv("MANAGED_AGENT_NETWORK_WORKER") != "enabled" {
		return
	}
	pins, err := manLoadPins()
	if err != nil {
		log.Print("managed network worker: invalid configured pins")
		return
	}
	go func() {
		var store *manStore
		for ctx.Err() == nil {
			var err error
			store, err = manOpen(manDir)
			if err == nil {
				break
			}
			log.Print("managed network worker: journal unavailable")
			select {
			case <-ctx.Done():
				return
			case <-time.After(20 * time.Second):
			}
		}
		if store == nil {
			return
		}
		defer store.close()
		w := manEngine{store: store, native: manKubectl{}, now: time.Now, permit: manPermit, guard: pins.guard, publish: manPublish}
		tick := time.NewTicker(20 * time.Second)
		defer tick.Stop()
		for ctx.Err() == nil {
			c, cancel := context.WithTimeout(ctx, 55*time.Second)
			if rows, err := manList(c); err == nil {
				manBatch(c, rows, func(ctx context.Context, m managedCustodyMeta) error {
					e := w.one(ctx, m)
					if e != nil {
						log.Print("managed network worker: lease reconcile rejected")
					}
					return e
				})
			} else {
				log.Print("managed network worker: lease roster unavailable")
			}
			cancel()
			select {
			case <-ctx.Done():
				return
			case <-tick.C:
			}
		}
	}()
}
