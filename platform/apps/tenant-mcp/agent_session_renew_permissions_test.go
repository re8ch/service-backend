package main

import (
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"testing"
)

func TestRenewalNativePendingModeRepairKeepsActiveAndBackupStrict(t *testing.T) {
	for _, kind := range []string{"partial-pending", "active-open", "backup-open", "pending-link"} {
		t.Run(kind, func(t *testing.T) {
			dir := filepath.Join(t.TempDir(), "private")
			if e := os.Mkdir(dir, 0700); e != nil {
				t.Fatal(e)
			}
			name := "session.pending"
			if kind == "active-open" {
				name = "session.json"
			}
			if kind == "backup-open" {
				name = "session.previous"
			}
			path := filepath.Join(dir, name)
			if kind == "pending-link" {
				if e := os.Symlink(filepath.Join(t.TempDir(), "outside"), path); e != nil {
					t.Fatal(e)
				}
			} else {
				if e := os.WriteFile(path, []byte("private-test-fixture"), 0644); e != nil {
					t.Fatal(e)
				}
			}
			// Run the actual production guard against a private local directory. The
			// host test user's UID represents container-root; all other checks are exact.
			script := strings.ReplaceAll(agentRenewPrivateGuard, "/root/.re8ch", dir)
			script = strings.ReplaceAll(script, "= 0;", "= "+strconv.Itoa(os.Getuid())+";")
			if runtime.GOOS == "darwin" {
				script = "stat() { if test \"$1\" = -c; then shift; fmt=$1; shift; if test \"$fmt\" = %a; then fmt=%Lp; fi; /usr/bin/stat -f \"$fmt\" \"$@\"; else /usr/bin/stat \"$@\"; fi; }; " + script
			}
			err := exec.Command("/bin/sh", "-c", script).Run()
			if kind != "partial-pending" {
				if err == nil {
					t.Fatal("unsafe existing path accepted")
				}
				return
			}
			if err != nil {
				t.Fatal("partial upload could not be cleaned", err)
			}
			info, e := os.Stat(path)
			if e != nil || info.Mode().Perm() != 0600 {
				t.Fatal("pending permissions not repaired", e)
			}
		})
	}
}
