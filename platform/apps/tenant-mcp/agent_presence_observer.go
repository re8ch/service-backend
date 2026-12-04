package main

import (
	"context"
	"crypto/sha256"
	"fmt"
	"net/http"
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

func publishMCPSessionPresence(ctx context.Context, id identity, sessionRef, displayName, activity string) error {
	if id.Service || id.Subject == "" || id.Tenant == "" || sessionRef == "" {
		return nil
	}
	if displayName == "" {
		displayName = "Codex MCP session"
	}
	if activity == "" {
		activity = "coordination"
	}
	requestCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	_, err := identityRPC(requestCtx, id, contextRPCURL("upsert_my_codex_session_agent"), map[string]any{
		"p_session_ref": sessionRef, "p_display_name": displayName,
		"p_reported_state": "working", "p_activity_category": activity,
	})
	return err
}

func endMCPSessionPresence(ctx context.Context, id identity, sessionRef string) {
	if id.Service || id.Subject == "" || sessionRef == "" {
		return
	}
	requestCtx, cancel := context.WithTimeout(ctx, 2*time.Second)
	defer cancel()
	_, _ = identityRPC(requestCtx, id, contextRPCURL("end_my_codex_session_agent"), map[string]any{"p_session_ref": sessionRef})
}

func agentPresenceObserver(next mcp.MethodHandler) mcp.MethodHandler {
	return func(ctx context.Context, method string, request mcp.Request) (mcp.Result, error) {
		call, ok := request.(*mcp.CallToolRequest)
		automatic, _ := ctx.Value(mcpPresenceAutomaticKey{}).(bool)
		if ok && automatic {
			if id, present := ctx.Value(identityKey{}).(identity); present {
				_ = publishMCPSessionPresence(ctx, id, mcpPresenceSessionRef(ctx), "Codex MCP session", toolActivityCategory(call.Params.Name))
			}
		}
		return next(ctx, method, request)
	}
}
