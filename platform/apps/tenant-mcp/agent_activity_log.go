package main

import (
	"crypto/md5"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"log"
	"os"
	"sync"
	"time"
)

// agentActivityLogger writes one structured line per MCP tool call. The
// lines are the durable RSI activity source while the identity-hosted
// ledger table is not delivered; they carry no tool arguments, results or
// user identifiers, only the public pseudonymous agentRef.
var agentActivityLogger = log.New(os.Stdout, "", 0)

type agentActivityRecord struct {
	AgentRef         string
	TenantRef        string
	Harness          string
	ClientVersion    any
	ToolName         string
	ActivityCategory string
	Outcome          string
	ErrorClass       any
	LatencyMS        int64
	AttemptSeq       int
	OccurredAt       time.Time
}

// sessionAgentRef mirrors core.session_agent_ref so log lines join with the
// public agent directory.
func sessionAgentRef(subject, sessionRef string) string {
	sum := md5.Sum([]byte(subject + ":" + sessionRef))
	return "codex-" + hex.EncodeToString(sum[:])[:24]
}

func newAgentActivityEventID() string {
	var b [16]byte
	if _, err := rand.Read(b[:]); err != nil {
		return ""
	}
	return "aae_" + hex.EncodeToString(b[:])
}

func logAgentActivity(r agentActivityRecord) {
	data, err := json.Marshal(map[string]any{
		"timestamp": time.Now().UTC().Format(time.RFC3339Nano), "event": "agent-activity", "schemaVersion": 1,
		"component": "tenant-mcp", "eventId": newAgentActivityEventID(), "agentRef": r.AgentRef,
		"tenantRef": r.TenantRef, "harness": r.Harness, "clientVersion": r.ClientVersion, "kind": "tool_call",
		"toolName": r.ToolName, "activityCategory": r.ActivityCategory, "outcome": r.Outcome,
		"errorClass": r.ErrorClass, "latencyMs": r.LatencyMS, "attemptSeq": r.AttemptSeq,
		"occurredAt": r.OccurredAt.UTC().Format(time.RFC3339Nano),
	})
	if err == nil {
		agentActivityLogger.Print(string(data))
	}
}

// attemptCounter counts consecutive calls of the same tool per session,
// matching attempt_seq in core.agent_activity_events.
type attemptCounter struct {
	mu   sync.Mutex
	last map[string]attemptState
}

type attemptState struct {
	tool  string
	count int
}

const maxTrackedActivitySessions = 10000

var agentActivityAttempts = &attemptCounter{last: map[string]attemptState{}}

func (c *attemptCounter) next(sessionRef, tool string) int {
	c.mu.Lock()
	defer c.mu.Unlock()
	state, ok := c.last[sessionRef]
	if ok && state.tool == tool {
		state.count++
	} else {
		if !ok && len(c.last) >= maxTrackedActivitySessions {
			c.last = map[string]attemptState{}
		}
		state = attemptState{tool: tool, count: 1}
	}
	c.last[sessionRef] = state
	return state.count
}
