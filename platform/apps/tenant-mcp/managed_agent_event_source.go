package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"io"
	"mime/multipart"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const maeSourceLimit int64 = 64 << 20
const maeFileLimit int64 = 8 << 20

// Embedding bytes.Buffer would promote ReadFrom and bypass Write via io.Copy.
type maeBoundedOutput struct{ buffer bytes.Buffer }

func (b *maeBoundedOutput) Len() int      { return b.buffer.Len() }
func (b *maeBoundedOutput) Bytes() []byte { return b.buffer.Bytes() }

func (b *maeBoundedOutput) Write(p []byte) (int, error) {
	if b.Len()+len(p) > 16<<20 {
		return 0, manBad
	}
	return b.buffer.Write(p)
}

type maeSource struct{ dir, path, sha string }

func maeGitEnvironment() []string {
	env := []string{"PATH=/usr/bin:/bin", "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_CONFIG_SYSTEM=/dev/null", "GIT_TERMINAL_PROMPT=0", "GIT_NO_LAZY_FETCH=1"}
	// Only operator-configured, credential-free egress may accompany public Git.
	for _, name := range []string{"HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY", "https_proxy", "http_proxy", "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR"} {
		value := os.Getenv(name)
		if value == "" {
			continue
		}
		if strings.Contains(strings.ToLower(name), "proxy") && !strings.Contains(strings.ToLower(name), "no_proxy") {
			u, e := url.Parse(value)
			if e != nil || u.User != nil || (u.Scheme != "http" && u.Scheme != "https") {
				continue
			}
		}
		env = append(env, name+"="+value)
	}
	return env
}
func maeGit(ctx context.Context, dir string, args ...string) ([]byte, error) {
	args = append([]string{"-c", "core.hooksPath=/dev/null", "-c", "http.followRedirects=false", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always", "-C", dir}, args...)
	c := exec.CommandContext(ctx, "/usr/bin/git", args...)
	c.Env = maeGitEnvironment()
	c.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}
	var stdout maeBoundedOutput
	c.Stdout = &stdout
	if e := c.Start(); e != nil {
		return nil, manBad
	}
	done := make(chan struct{})
	defer close(done)
	go func() {
		tick := time.NewTicker(100 * time.Millisecond)
		defer tick.Stop()
		for {
			select {
			case <-done:
				return
			case <-ctx.Done():
				_ = syscall.Kill(-c.Process.Pid, syscall.SIGKILL)
				return
			case <-tick.C:
				var size int64
				_ = filepath.WalkDir(dir, func(path string, d os.DirEntry, e error) error {
					if e != nil {
						return nil
					}
					if d.Type().IsRegular() {
						s, e := d.Info()
						if e == nil {
							size += s.Size()
						}
					}
					return nil
				})
				if size > 2*maeSourceLimit {
					_ = syscall.Kill(-c.Process.Pid, syscall.SIGKILL)
					return
				}
			}
		}
	}()
	if c.Wait() != nil || stdout.Len() > 16<<20 {
		return nil, manBad
	}
	return stdout.Bytes(), nil
}
func maeBuildSource(ctx context.Context, repo, revision string) (out maeSource, err error) {
	if !maeOwners[repo] || !maeSHA.MatchString(revision) {
		return out, manBad
	}
	ctx, cancel := context.WithTimeout(ctx, 90*time.Second)
	defer cancel()
	dir, e := os.MkdirTemp("/var/lib/tenant-platform", "event-source-")
	if e != nil {
		return out, manBad
	}
	out.dir = dir
	defer func() {
		if err != nil {
			os.RemoveAll(dir)
		}
	}()
	if _, e = maeGit(ctx, dir, "init", "--bare", "."); e != nil {
		return out, manBad
	}
	if _, e = maeGit(ctx, dir, "fetch", "--depth=1", "--no-tags", "--no-recurse-submodules", "https://github.com/"+repo+".git", revision); e != nil {
		return out, manBad
	}
	return maeSourceBundle(ctx, dir, revision)
}

// Kept separate so real local Git fixtures can verify the exact shallow bundle
// and object/tree constraints without a network or a production credential.
func maeSourceBundle(ctx context.Context, dir, revision string) (maeSource, error) {
	var out maeSource
	head, e := maeGit(ctx, dir, "rev-parse", "FETCH_HEAD^{commit}")
	if e != nil || strings.TrimSpace(string(head)) != revision {
		return out, manBad
	}
	tree, e := maeGit(ctx, dir, "ls-tree", "-r", "-z", "-l", revision)
	if e != nil {
		return out, manBad
	}
	var total int64
	count := 0
	for _, row := range bytes.Split(tree, []byte{0}) {
		if len(row) == 0 {
			continue
		}
		meta, name, ok := bytes.Cut(row, []byte{'\t'})
		fields := strings.Fields(string(meta))
		if !ok || len(fields) != 4 || !maeSafePath(string(name)) {
			return out, manBad
		}
		count++
		if count > 20000 {
			return out, manBad
		}
		// Gitlinks remain explicitly uninitialized, as in a normal nonrecursive
		// checkout. Never interpret them as an instruction to fetch another repo.
		if fields[0] == "160000" && fields[1] == "commit" {
			continue
		}
		if (fields[0] != "100644" && fields[0] != "100755") || fields[1] != "blob" {
			return out, manBad
		}
		n, e := strconv.ParseInt(fields[3], 10, 64)
		if e != nil || n < 0 || n > maeFileLimit {
			return out, manBad
		}
		total += n
		if total > maeSourceLimit {
			return out, manBad
		}
	}
	if _, e = maeGit(ctx, dir, "update-ref", "refs/heads/provider-source", revision); e != nil {
		return out, manBad
	}
	path := filepath.Join(dir, "source.bundle")
	if _, e = maeGit(ctx, dir, "bundle", "create", path, "refs/heads/provider-source"); e != nil {
		return out, manBad
	}
	f, e := os.Open(path)
	if e != nil {
		return out, manBad
	}
	defer f.Close()
	st, e := f.Stat()
	if e != nil || st.Size() > maeSourceLimit || st.Size() < 16 {
		return out, manBad
	}
	h := sha256.New()
	if _, e = io.Copy(h, f); e != nil {
		return out, manBad
	}
	return maeSource{dir, path, hex.EncodeToString(h.Sum(nil))}, nil
}
func maeSafePath(path string) bool {
	if path == "" || strings.ContainsAny(path, "\\\x00\r\n") || strings.HasPrefix(path, "/") {
		return false
	}
	for _, part := range strings.Split(path, "/") {
		if part == "" || part == "." || part == ".." || strings.EqualFold(part, ".git") {
			return false
		}
	}
	return true
}
func maeUploadPart(ctx context.Context, base, path string, source io.Reader, max int64) error {
	var body bytes.Buffer
	w := multipart.NewWriter(&body)
	part, e := w.CreateFormFile("file", path)
	if e != nil {
		return manBad
	}
	n, e := io.Copy(part, io.LimitReader(source, max+1))
	if e != nil || n > max || w.Close() != nil {
		return manBad
	}
	_, e = cubeCustodyRequest(ctx, "POST", base+"/files?path="+url.QueryEscape(path), body.Bytes(), w.FormDataContentType())
	if e != nil {
		return manBad
	}
	return nil
}
func maeUpload(ctx context.Context, base string, p maeManifest, envelope []byte, bundlePath string) error {
	if !manDigest.MatchString(p.EventSHA) {
		return manBad
	}
	// Atomic exclusive reservation is the multi-replica fence. An incomplete
	// existing directory is UNKNOWN and is never overwritten or blindly retried.
	arg := base64.StdEncoding.EncodeToString([]byte(p.EventSHA))
	script := `import base64,os,stat,sys
os.umask(0o077)
def directory(path):
 fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW);s=os.fstat(fd)
 if s.st_uid!=0 or stat.S_IMODE(s.st_mode)!=0o700: raise ValueError()
 return fd
root=directory('.re8ch');os.fchdir(root)
try: os.mkdir('events',0o700)
except FileExistsError: pass
parent=directory('events');os.fchdir(parent)
name=base64.b64decode(sys.argv[1],validate=True).decode()
if len(name)!=64 or any(c not in '0123456789abcdef' for c in name): raise ValueError()
os.mkdir(name,0o700)
child=directory(name);os.fchdir(child)
for entry in ('bundle.git','envelope.json','manifest.json'):
 f=os.open(entry,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600);os.fsync(f);os.close(f)
os.fsync(child);os.close(child);os.fsync(parent)
os.close(parent);os.close(root)
`
	if cubeCustodyCommand(ctx, base, "exec /usr/bin/python3 -I -B - "+arg+" >/dev/null 2>&1 <<'PY'\n"+script+"\nPY") != nil {
		return manBad
	}
	dir := "/root/.re8ch/events/" + p.EventSHA
	f, e := os.Open(bundlePath)
	if e != nil {
		return manBad
	}
	defer f.Close()
	if maeUploadPart(ctx, base, dir+"/bundle.git", f, maeSourceLimit) != nil || maeUploadPart(ctx, base, dir+"/envelope.json", bytes.NewReader(envelope), 48000) != nil {
		return manBad
	}
	raw, _ := json.Marshal(p)
	// The manifest is the last upload. Its complete digest and binding are read
	// back even after a transport error; no request is ever retransmitted here.
	_ = maeUploadPart(ctx, base, dir+"/manifest.json", bytes.NewReader(raw), 16000)
	read, e := maePrivateRead(ctx, base, dir+"/manifest.json", 16000)
	if e != nil || !bytes.Equal(read, raw) {
		return manBad
	}
	return nil
}
