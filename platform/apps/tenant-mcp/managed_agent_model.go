package main

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"log"
	"mime/multipart"
	"net/url"
	"os"
	"reflect"
	"strings"
	"time"
)

// The first projection is deliberately fixed to the reviewed Aurora identity.
// Neither callers nor model-generated input can choose a Secret or destination.
const mamUID = "43aafdd3-a1aa-4e90-9f65-9b0ae08eb436"
const mamUser = "a5881e3d-c8ca-4662-9d0f-bd41b3e79dcd"
const mamProvider = "1ec5b2aff241444abfa0540eff315be1"
const mamHardCutoff = "2026-12-07T15:50:00Z"
const mamPath = "/root/.re8ch/model-credential.json"

type mamCredential struct {
	APIKey          string    `json:"apiKey"`
	ExpiresAt       time.Time `json:"expiresAt"`
	RuntimeUID      string    `json:"runtimeUID"`
	UserID          string    `json:"userId"`
	OrganizationRef string    `json:"organizationRef"`
	CustodyRef      string    `json:"custodyRef"`
	AuthorizationID string    `json:"authorizationId"`
}
type mamProof struct {
	Action          string    `json:"action"`
	SHA             string    `json:"sha"`
	AuthorizationID string    `json:"authorizationId"`
	RuntimeUID      string    `json:"runtimeUID"`
	UserID          string    `json:"userId"`
	ProviderID      string    `json:"providerSandboxId"`
	SessionID       string    `json:"sessionId"`
	Lease           string    `json:"lease"`
	Generation      string    `json:"generation"`
	ExpiresAt       time.Time `json:"expiresAt"`
}

func mamDeadline(m managedCustodyMeta, now time.Time) (time.Time, error) {
	cutoff, e := time.Parse(time.RFC3339, os.Getenv("AGENT_TOWN_MODEL_CUTOFF"))
	if e != nil {
		return time.Time{}, manBad
	}
	standing, e := time.Parse(time.RFC3339Nano, m.StandingGrantUntil)
	if e != nil {
		return time.Time{}, manBad
	}
	hard, _ := time.Parse(time.RFC3339, mamHardCutoff)
	for _, limit := range []time.Time{standing, hard} {
		if limit.Before(cutoff) {
			cutoff = limit
		}
	}
	if !cutoff.After(now) {
		return time.Time{}, manBad
	}
	return cutoff.UTC(), nil
}
func mamEligible(m managedCustodyMeta) bool {
	return m.RuntimeUID == mamUID && m.UserID == mamUser && m.ProviderSandboxID == mamProvider && m.OrganizationRef == "re8ch" && m.CustodyRef == "credential://agent-session/"+mamUID
}
func mamCommand(ctx context.Context, base string, p mamProof, action string) error {
	p.Action = action
	b, e := json.Marshal(p)
	if e != nil {
		return manBad
	}
	// Only public scope and a digest enter process argv. The private JSON uses /files.
	return cubeCustodyCommand(ctx, base, "exec /usr/bin/python3 -I -B - "+base64.StdEncoding.EncodeToString(b)+" >/dev/null 2>&1 <<'PY'\n"+mamGuest+"\nPY")
}
func projectManagedAgentModel(ctx context.Context, m managedCustodyMeta) error {
	if os.Getenv("MANAGED_AGENT_MODEL_PROJECTION") != "enabled" {
		return nil
	}
	if !mamEligible(m) {
		return nil
	}
	t, _, e := manLease(m, time.Now())
	if e != nil {
		return manBad
	}
	expiry, e := mamDeadline(m, time.Now())
	if e != nil {
		return manBad
	}
	check := func() bool {
		p, e := manPermit(ctx, m)
		if e != nil || !reflect.DeepEqual(p, m) {
			return false
		}
		_, e = agentCustodyValidateTarget(ctx, t)
		return e == nil && cubeCustodyControl(ctx, t, false) == nil
	}
	if !check() {
		return manBad
	}
	key, e := kubeSecretValue(ctx, "tenant-infrastructure", "agent-town-codex-aurora", "api-key")
	if e != nil || len(key) < 16 || len(key) > 8192 || strings.ContainsAny(key, "\r\n\x00") {
		return manBad
	}
	raw, e := json.Marshal(mamCredential{key, expiry, m.RuntimeUID, m.UserID, "re8ch", "credential://agent-model/" + m.RuntimeUID, m.AuthorizationID})
	key = ""
	if e != nil {
		return manBad
	}
	defer clear(raw)
	p := mamProof{SHA: manHash(raw), AuthorizationID: m.AuthorizationID, RuntimeUID: m.RuntimeUID, UserID: m.UserID, ProviderID: m.ProviderSandboxID, SessionID: m.SessionID, Lease: m.ExpiresAt, Generation: m.RuntimeGeneration, ExpiresAt: expiry}
	base := "/sandbox/" + url.PathEscape(m.ProviderSandboxID) + "/49983"
	if !check() {
		return manBad
	}
	if mamCommand(ctx, base, p, "inspect") == nil {
		if !check() {
			return manBad
		}
		return nil
	}
	// A completed pending upload can recover a lost HTTP response without
	// re-uploading. A durable attempt marker forbids replay of an unknown upload.
	if mamCommand(ctx, base, p, "commit") == nil {
		if !check() {
			return manBad
		}
		return nil
	}
	if mamCommand(ctx, base, p, "reserve") != nil {
		return manBad
	}
	defer func() { _ = mamCommand(ctx, base, p, "cleanup") }()
	if !check() {
		return manBad
	}
	var body bytes.Buffer
	w := multipart.NewWriter(&body)
	part, e := w.CreateFormFile("file", "/root/.re8ch/model-pending-"+p.SHA)
	if e != nil {
		return manBad
	}
	if _, e = part.Write(raw); e != nil {
		return manBad
	}
	if w.Close() != nil {
		return manBad
	}
	defer clear(body.Bytes())
	_, _ = cubeCustodyRequest(ctx, "POST", base+"/files?path="+url.QueryEscape("/root/.re8ch/model-pending-"+p.SHA), body.Bytes(), w.FormDataContentType())
	if !check() {
		return manBad
	}
	// Inspect the private sink after every result, including timeout. Never resend.
	if mamCommand(ctx, base, p, "commit") != nil || !check() {
		return manBad
	}
	return nil
}

// The attempt marker contains only a digest. It persists across process restart;
// an uncertain upload is inspected, never repeated. Failures keep model notready
// while the network controller continues renewing tools independently.
const mamGuest = `
import base64,datetime,hashlib,json,os,re,stat,sys
os.umask(0o077)
def need(v):
 if not v: raise ValueError()
def stamp(s): return datetime.datetime.fromisoformat(s.replace('Z','+00:00'))
def now(): return datetime.datetime.now(datetime.timezone.utc)
def read(path,limit=16000):
 fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
 with os.fdopen(fd,'rb') as f:
  st=os.fstat(f.fileno()); need(st.st_uid==0 and stat.S_ISREG(st.st_mode) and stat.S_IMODE(st.st_mode)==0o600 and st.st_nlink==1 and st.st_size<=limit)
  b=f.read(limit+1);need(len(b)<=limit);return b
need(os.geteuid()==0)
a=json.loads(base64.b64decode(sys.argv[1],validate=True));need(re.fullmatch('[a-f0-9]{64}',a['sha']))
fd=os.open('.re8ch',os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW);st=os.fstat(fd);need(st.st_uid==0 and stat.S_IMODE(st.st_mode)==0o700);os.fchdir(fd)
sha=a['sha'];pending='model-pending-'+sha;attempt='model-attempt-'+hashlib.sha256(a['authorizationId'].encode()).hexdigest();lock='managed-session.lock';owner='model-projection-owner'
def scope():
 need(now()<stamp(a['expiresAt'])<=stamp('2026-12-07T15:50:00Z'))
 need(not os.path.lexists('managed-revoked-'+hashlib.sha256(a['authorizationId'].encode()).hexdigest()) and not os.path.lexists('session.managed-pending'))
 f=json.loads(read('session.json',48000));s=f['managedScope']
 for k in ('authorizationId','runtimeUID','userId','providerSandboxId'): need(s[k]==a[k])
 need(s['custodyRef']=='credential://agent-session/'+a['runtimeUID'] and f['runtimeUID']==a['runtimeUID'] and f['userId']==a['userId'] and f['organizationRef']=='re8ch' and f['managedRuntimeGeneration']==a['generation'])
 need(stamp(f['expiresAt'])==stamp(a['lease']) and now()<stamp(f['expiresAt']))
 claims=f['session']['access_token'].split('.')[1];c=json.loads(base64.urlsafe_b64decode(claims+'='*(-len(claims)%4)))
 need(c['sub']==a['userId'] and c['session_id']==a['sessionId'] and datetime.datetime.fromtimestamp(c['exp'],datetime.timezone.utc)>=stamp(a['lease']))
def exact(path):
 b=read(path);need(hashlib.sha256(b).hexdigest()==sha);f=json.loads(b)
 need(set(f)==set(('apiKey','expiresAt','runtimeUID','userId','organizationRef','custodyRef','authorizationId')))
 need(isinstance(f['apiKey'],str) and 16<=len(f['apiKey'])<=8192 and not any(c in f['apiKey'] for c in '\r\n\x00'))
 for k in ('authorizationId','runtimeUID','userId'): need(f[k]==a[k])
 need(f['organizationRef']=='re8ch' and f['custodyRef']=='credential://agent-model/'+a['runtimeUID'] and stamp(f['expiresAt'])==stamp(a['expiresAt']))
def write(path,b):
 f=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
 with os.fdopen(f,'wb') as out: out.write(b);out.flush();os.fsync(out.fileno())
def own(): return read(lock+'/'+owner,128)==sha.encode()
if a['action']=='cleanup':
 need(own());
 if os.path.lexists(pending): os.unlink(pending)
 os.unlink(lock+'/'+owner);os.rmdir(lock);os.fsync(fd)
elif a['action']=='inspect':
 # Inspection acquires the same lock; no credential bytes are emitted.
 os.mkdir(lock,0o700)
 try: scope();exact('model-credential.json')
 finally: os.rmdir(lock);os.fsync(fd)
else:
 if a['action']=='reserve':
  os.mkdir(lock,0o700)
  try:
   write(lock+'/'+owner,sha.encode());scope()
   need(not os.path.lexists(attempt) and not os.path.lexists(pending) and not os.path.lexists('model-credential.json'))
   write(attempt,sha.encode());write(pending,b'');os.fsync(fd)
  except:
   if os.path.lexists(lock+'/'+owner): os.unlink(lock+'/'+owner)
   os.rmdir(lock);raise
 elif a['action']=='commit':
  if not os.path.lexists(lock):
   os.mkdir(lock,0o700);write(lock+'/'+owner,sha.encode())
  try:
   need(own() and read(attempt,128)==sha.encode());scope();exact(pending)
   if os.path.lexists('model-credential.json'): exact('model-credential.json')
   scope();os.replace(pending,'model-credential.json');os.fsync(fd)
  finally:
   if own(): os.unlink(lock+'/'+owner);os.rmdir(lock);os.fsync(fd)
 else: raise ValueError()
os.close(fd)
`

func reportManagedAgentModel(ctx context.Context, m managedCustodyMeta) {
	if e := projectManagedAgentModel(ctx, m); e != nil {
		log.Print("managed model projection: notready")
	}
}
