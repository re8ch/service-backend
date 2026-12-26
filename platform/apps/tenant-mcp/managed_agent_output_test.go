package main

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"strings"
	"testing"
)

func TestMaeCopyPathRetainsOutputLimit(t *testing.T) {
	var output maeBoundedOutput
	// Hide WriterTo so io.Copy exercises the destination's interface selection,
	// as os/exec does when draining a child process pipe.
	reader := struct{ io.Reader }{strings.NewReader(strings.Repeat("x", (16<<20)+1))}
	_, err := io.Copy(&output, reader)
	if err == nil || output.Len() > 16<<20 {
		t.Fatalf("copy exceeded bounded output: bytes=%d rejected=%v", output.Len(), err != nil)
	}
}

func TestMaeGitlinksCountTowardEntryLimit(t *testing.T) {
	dir := t.TempDir()
	git := func(input string, args ...string) string {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
		cmd.Env = append(os.Environ(), "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_AUTHOR_NAME=Fixture", "GIT_AUTHOR_EMAIL=fixture@example.test", "GIT_COMMITTER_NAME=Fixture", "GIT_COMMITTER_EMAIL=fixture@example.test")
		cmd.Stdin = strings.NewReader(input)
		result, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("fixture Git failed: %s", result)
		}
		return strings.TrimSpace(string(result))
	}
	git("", "init", "--bare", ".")
	var entries strings.Builder
	for i := 0; i < 20001; i++ {
		fmt.Fprintf(&entries, "160000 commit %s\tentry%05d\n", strings.Repeat("a", 40), i)
	}
	tree := git(entries.String(), "mktree", "--missing")
	revision := git("fixture\n", "commit-tree", tree)
	git("", "-c", "protocol.file.allow=always", "fetch", ".", revision)
	if _, err := maeSourceBundle(context.Background(), dir, revision); err == nil {
		t.Fatal("source tree bypassed entry cap through gitlinks")
	}
}
