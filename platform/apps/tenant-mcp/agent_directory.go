package main

import (
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type agentDirectoryEntry struct {
	AgentRef         string  `json:"agent_ref"`
	DisplayName      string  `json:"display_name"`
	RoleTitle        string  `json:"role_title"`
	AvatarURL        *string `json:"avatar_url"`
	State            string  `json:"state"`
	ActivityCategory string  `json:"activity_category"`
	StatusStartedAt  string  `json:"status_started_at"`
	HeartbeatAt      *string `json:"heartbeat_at"`
	PublicStatusURL  *string `json:"public_status_url"`
	PublicWorkURL    *string `json:"public_work_url"`
}

type agentSessionDescribeInput struct {
	DisplayName      string `json:"displayName" jsonschema:"Short public name for this temporary Agent session"`
	ActivityCategory string `json:"activityCategory" jsonschema:"Coarse public activity: coordination, research, planning, implementation, review, testing, security, release, operations, reporting, or waiting_approval"`
	ReportedState    string `json:"reportedState,omitempty" jsonschema:"Optional A2A-style task state: working (default), waiting (blocked on input or approval), idle (done), or degraded"`
	WorkRef          string `json:"workRef,omitempty" jsonschema:"Optional single work reference: github:pr:OWNER/REPO#N, github:run:OWNER/REPO/RUN_ID, agenttown:run:REF, agenttown:task:REF or workorder:ID. Kept until replaced."`
	SubagentLabel    string `json:"subagentLabel,omitempty" jsonschema:"Optional. Set only from a subagent: a short stable label (for example reviewer-1) that publishes it as a separate subagent of this session"`
}

var subagentLabel = regexp.MustCompile(`^[a-z0-9][a-z0-9_-]{0,39}$`)

func (s *server) registerAgentDirectoryTools(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{
		Annotations: toolAnnotations("agent_directory_list"),
		Name:        "agent_directory_list",
		Description: "List agents visible in the active organization with their liveness and public activity status. Returns no private runtime details.",
	}, func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
		id, err := identityFrom(ctx)
		if err != nil {
			return nil, nil, err
		}
		if err := requireActiveOrganization(ctx, id); err != nil {
			return nil, nil, err
		}
		_, _ = identityRPC(withoutToolDiagnostic(ctx), id, contextRPCURL("prune_expired_codex_session_agents"), map[string]any{})
		data, err := identityRPC(ctx, id, contextRPCURL("my_agent_directory"), map[string]any{})
		if err != nil {
			return nil, nil, err
		}
		var rows []agentDirectoryEntry
		if err := json.Unmarshal(data, &rows); err != nil {
			return nil, nil, errors.New("invalid Agent Directory response")
		}
		agents := make([]map[string]any, 0, len(rows))
		for _, row := range rows {
			if !organizationRef.MatchString(row.AgentRef) || row.DisplayName == "" || row.RoleTitle == "" || row.State == "" || row.ActivityCategory == "" {
				return nil, nil, errors.New("invalid Agent Directory response")
			}
			agents = append(agents, map[string]any{
				"agentRef": row.AgentRef, "displayName": row.DisplayName, "roleTitle": row.RoleTitle,
				"avatarUrl": row.AvatarURL, "state": row.State, "activityCategory": row.ActivityCategory,
				"statusStartedAt": row.StatusStartedAt, "heartbeatAt": row.HeartbeatAt,
				"publicStatusUrl": row.PublicStatusURL, "publicWorkUrl": row.PublicWorkURL,
			})
		}
		return nil, map[string]any{"organizationRef": id.Tenant, "agents": agents}, nil
	})
	mcp.AddTool(ms, &mcp.Tool{
		Annotations: toolAnnotations("agent_session_describe"),
		Name:        "agent_session_describe",
		Description: "Describe this temporary MCP session to coworkers using only a public display name and coarse activity category. Tool calls already create the temporary Agent automatically.",
	}, func(ctx context.Context, req *mcp.CallToolRequest, input agentSessionDescribeInput) (*mcp.CallToolResult, any, error) {
		id, err := identityFrom(ctx)
		if err != nil {
			return nil, nil, err
		}
		sessionRef := mcpPresenceSessionRef(ctx)
		if sessionRef == "" {
			return nil, nil, errors.New("an initialized MCP session is required")
		}
		harness, _ := sessionClient(req)
		update := presenceUpdate{SessionRef: sessionRef, Harness: harness, DisplayName: input.DisplayName,
			ReportedState: input.ReportedState, ActivityCategory: input.ActivityCategory, WorkRef: input.WorkRef}
		if input.SubagentLabel != "" {
			if !subagentLabel.MatchString(input.SubagentLabel) {
				return nil, nil, errors.New("subagentLabel must be 1-40 lowercase letters, digits, - or _")
			}
			update.ParentSessionRef = sessionRef
			update.SessionRef = fmt.Sprintf("sub:%x", sha256.Sum256([]byte(sessionRef+"\x00"+input.SubagentLabel)))[:36]
		}
		data, err := publishMCPSessionPresence(ctx, id, update)
		if err != nil {
			return nil, nil, err
		}
		output := map[string]any{"published": true, "organizationRef": id.Tenant}
		var published struct {
			AgentRef       string  `json:"agent_ref"`
			ParentAgentRef *string `json:"parent_agent_ref"`
			WorkRef        *string `json:"work_ref"`
		}
		if json.Unmarshal(data, &published) == nil && published.AgentRef != "" {
			output["agentRef"] = published.AgentRef
			if published.ParentAgentRef != nil {
				output["parentAgentRef"] = *published.ParentAgentRef
			}
			if published.WorkRef != nil {
				output["workRef"] = *published.WorkRef
			}
		}
		return nil, output, nil
	})
}
