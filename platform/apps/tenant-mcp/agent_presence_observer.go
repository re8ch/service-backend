package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type mcpPresenceSessionKey struct{}
type mcpPresenceAutomaticKey struct{}

func automaticMCPSessionPresence(request *http.Request) bool {
	if request.Header.Get("X-Re8ch-Agent-Presence") == "auto" {
		return true
	}
	switch request.URL.Path {
	case "/mcp", "/plugin/mcp", "/tenant-plugin/mcp", "/tenant-native/mcp":
		return true
	default:
		return false
	}
}

func verifiedMCPPresenceSessionRef(request *http.Request, id identity) string {
	if value := strings.TrimSpace(request.Header.Get("Mcp-Session-Id")); value != "" && len(value) <= 256 {
		return "mcp:" + value
	}
	if claims, err := decodeClaims(id.Token); err == nil && claims.SessionID != "" {
		return "auth:" + claims.SessionID
	}
	if id.Token == "" {
		return ""
	}
	return fmt.Sprintf("auth:%x", sha256.Sum256([]byte(id.Token)))
}

func mcpPresenceSessionRef(ctx context.Context) string {
	value, _ := ctx.Value(mcpPresenceSessionKey{}).(string)
	return value
}

func toolActivityCategory(name string) string {
	switch {
	case strings.Contains(name, "search"), strings.Contains(name, "query"), strings.Contains(name, "read"), strings.Contains(name, "list"), strings.Contains(name, "get"):
		return "research"
	case strings.Contains(name, "review"), strings.Contains(name, "diff"):
		return "review"
	case strings.Contains(name, "test"), strings.Contains(name, "health"), strings.Contains(name, "verify"):
		return "testing"
	case strings.Contains(name, "deploy"), strings.Contains(name, "release"):
		return "release"
	case strings.Contains(name, "delete"), strings.Contains(name, "apply"), strings.Contains(name, "create"), strings.Contains(name, "update"), strings.Contains(name, "set"), strings.Contains(name, "send"):
		return "implementation"
	default:
		return "coordination"
	}
}

// presenceUpdate is one heartbeat for a session-scoped temporary Agent. An
// empty DisplayName or WorkRef keeps whatever the session described earlier.
type presenceUpdate struct {
	SessionRef       string
	ParentSessionRef string
	Harness          string
	DisplayName      string
	ReportedState    string
	ActivityCategory string
	WorkRef          string
}

func harnessLabel(harness string) string {
	switch harness {
	case "claude":
		return "Claude"
	case "codex":
		return "Codex"
	case "gemini":
		return "Gemini"
	case "cursor":
		return "Cursor"
	default:
		return "MCP"
	}
}

// sessionClient identifies the harness from the MCP initialize clientInfo.
// It is a self-declared label for coworker display and RSI grouping only,
// never an authorization input.
func sessionClient(request mcp.Request) (harness, version string) {
	harness = "other"
	if request == nil {
		return harness, ""
	}
	session, ok := request.GetSession().(*mcp.ServerSession)
	if !ok || session == nil {
		return harness, ""
	}
	params := session.InitializeParams()
	if params == nil || params.ClientInfo == nil {
		return harness, ""
	}
	name := strings.ToLower(params.ClientInfo.Name)
	switch {
	case strings.Contains(name, "claude"), strings.Contains(name, "anthropic"):
		harness = "claude"
	case strings.Contains(name, "codex"), strings.Contains(name, "openai"):
		harness = "codex"
	case strings.Contains(name, "gemini"), strings.Contains(name, "antigravity"):
		harness = "gemini"
	case strings.Contains(name, "cursor"):
		harness = "cursor"
	}
	if clientVersion.MatchString(params.ClientInfo.Version) {
		version = params.ClientInfo.Version
	}
	return harness, version
}

var clientVersion = regexp.MustCompile(`^[A-Za-z0-9 ._+-]{1,64}$`)
var activityErrorClass = regexp.MustCompile(`[^a-z0-9_]+`)

func publishMCPSessionPresence(ctx context.Context, id identity, update presenceUpdate) (json.RawMessage, error) {
	if id.Service || id.Subject == "" || id.Tenant == "" || update.SessionRef == "" {
		return nil, nil
	}
	if update.ActivityCategory == "" {
		update.ActivityCategory = "coordination"
	}
	if update.ReportedState == "" {
		update.ReportedState = "working"
	}
	if update.Harness == "" {
		update.Harness = "other"
	}
	optional := func(value string) any {
		if value == "" {
			return nil
		}
		return value
	}
	requestCtx, cancel := context.WithTimeout(withoutToolDiagnostic(ctx), 2*time.Second)
	defer cancel()
	data, err := identityRPC(requestCtx, id, contextRPCURL("upsert_my_session_agent"), map[string]any{
		"p_session_ref": update.SessionRef, "p_harness": update.Harness,
		"p_display_name": optional(update.DisplayName), "p_reported_state": update.ReportedState,
		"p_activity_category": update.ActivityCategory, "p_work_ref": optional(update.WorkRef),
		"p_parent_session_ref": optional(update.ParentSessionRef),
	})
	if err == nil || update.ParentSessionRef != "" || update.WorkRef != "" {
		return data, err
	}
	// Until the activity-ledger migration is applied, keep the legacy RPC.
	name := update.DisplayName
	if name == "" {
		name = harnessLabel(update.Harness) + " MCP session"
	}
	return identityRPC(requestCtx, id, contextRPCURL("upsert_my_codex_session_agent"), map[string]any{
		"p_session_ref": update.SessionRef, "p_display_name": name,
		"p_reported_state": update.ReportedState, "p_activity_category": update.ActivityCategory,
	})
}

// recordMCPActivity appends one RSI activity event. It never carries tool
// arguments or results and never fails the tool call.
func recordMCPActivity(ctx context.Context, id identity, sessionRef, harness, version, tool, activity string, result mcp.Result, callErr error, elapsed time.Duration) {
	if id.Service || id.Subject == "" || id.Tenant == "" || sessionRef == "" {
		return
	}
	occurred := time.Now().UTC().Add(-elapsed)
	outcome, errorClass := "ok", any(nil)
	if status, category := observedToolOutcome(ctx, result, callErr); status != "success" {
		outcome = "tool_error"
		if callErr != nil {
			outcome = "protocol_error"
		}
		if class := strings.Trim(activityErrorClass.ReplaceAllString(strings.ToLower(category), "_"), "_"); class != "" && len(class) <= 64 {
			errorClass = class
		}
	}
	var versionValue any
	if version != "" {
		versionValue = version
	}
	logAgentActivity(agentActivityRecord{
		AgentRef: sessionAgentRef(id.Subject, sessionRef), TenantRef: id.Tenant, Harness: harness,
		ClientVersion: versionValue, ToolName: tool, ActivityCategory: activity, Outcome: outcome,
		ErrorClass: errorClass, LatencyMS: elapsed.Milliseconds(),
		AttemptSeq: agentActivityAttempts.next(sessionRef, tool), OccurredAt: occurred,
	})
	requestCtx, cancel := context.WithTimeout(withoutToolDiagnostic(context.WithoutCancel(ctx)), 2*time.Second)
	defer cancel()
	_, _ = identityRPC(requestCtx, id, contextRPCURL("record_my_agent_activity"), map[string]any{
		"p_session_ref": sessionRef, "p_kind": "tool_call", "p_activity_category": activity,
		"p_tool_name": tool, "p_outcome": outcome, "p_error_class": errorClass,
		"p_latency_ms": elapsed.Milliseconds(), "p_client_version": versionValue,
	})
}

func endMCPSessionPresence(ctx context.Context, id identity, sessionRef string) {
	if id.Service || id.Subject == "" || sessionRef == "" {
		return
	}
	requestCtx, cancel := context.WithTimeout(withoutToolDiagnostic(ctx), 2*time.Second)
	defer cancel()
	_, _ = identityRPC(requestCtx, id, contextRPCURL("end_my_codex_session_agent"), map[string]any{"p_session_ref": sessionRef})
}

func agentPresenceObserver(next mcp.MethodHandler) mcp.MethodHandler {
	return func(ctx context.Context, method string, request mcp.Request) (mcp.Result, error) {
		call, ok := request.(*mcp.CallToolRequest)
		automatic, _ := ctx.Value(mcpPresenceAutomaticKey{}).(bool)
		id, present := ctx.Value(identityKey{}).(identity)
		if !ok || !automatic || !present {
			return next(ctx, method, request)
		}
		sessionRef := mcpPresenceSessionRef(ctx)
		harness, version := sessionClient(request)
		activity := toolActivityCategory(call.Params.Name)
		_, _ = publishMCPSessionPresence(ctx, id, presenceUpdate{SessionRef: sessionRef, Harness: harness, ActivityCategory: activity})
		started := time.Now()
		result, err := next(ctx, method, request)
		go recordMCPActivity(ctx, id, sessionRef, harness, version, call.Params.Name, activity, result, err, time.Since(started))
		return result, err
	}
}
