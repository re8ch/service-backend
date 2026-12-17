package main

import (
	"bytes"
	"encoding/json"
	"log"
	"strings"
	"testing"
	"time"
)

func TestSessionAgentRefMatchesSQL(t *testing.T) {
	// select 'codex-' || substr(md5('u:s'), 1, 24)
	if got := sessionAgentRef("u", "s"); got != "codex-10ee7f2d47fb2bbcbe8d8b13" {
		t.Fatalf("unexpected agent ref %q", got)
	}
}

func TestAttemptCounterCountsConsecutiveSameTool(t *testing.T) {
	c := &attemptCounter{last: map[string]attemptState{}}
	seq := []int{c.next("s", "a"), c.next("s", "a"), c.next("s", "b"), c.next("s", "a"), c.next("t", "a")}
	if want := []int{1, 2, 1, 1, 1}; !equalInts(seq, want) {
		t.Fatalf("got %v want %v", seq, want)
	}
}

func TestAgentActivityLogLineHasNoUserData(t *testing.T) {
	var buf bytes.Buffer
	old := agentActivityLogger
	agentActivityLogger = log.New(&buf, "", 0)
	defer func() { agentActivityLogger = old }()
	logAgentActivity(agentActivityRecord{AgentRef: sessionAgentRef("user-1", "sess"), TenantRef: "re8ch", Harness: "claude",
		ToolName: "agent_directory_list", ActivityCategory: "coordination", Outcome: "ok", LatencyMS: 12, AttemptSeq: 1, OccurredAt: time.Unix(0, 0)})
	var line map[string]any
	if err := json.Unmarshal(buf.Bytes(), &line); err != nil {
		t.Fatal(err)
	}
	if line["event"] != "agent-activity" || line["harness"] != "claude" || !strings.HasPrefix(line["eventId"].(string), "aae_") {
		t.Fatalf("bad line %v", line)
	}
	if strings.Contains(buf.String(), "user-1") || strings.Contains(buf.String(), "sess\"") {
		t.Fatalf("log leaks user or session: %s", buf.String())
	}
}

func equalInts(a, b []int) bool {
	if len(a) != len(b) {
		return false
	}
	for i := range a {
		if a[i] != b[i] {
			return false
		}
	}
	return true
}
