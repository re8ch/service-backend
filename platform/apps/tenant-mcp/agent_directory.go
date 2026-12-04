package main

import (
	"context"
	"encoding/json"
	"errors"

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
}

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
		_, _ = identityRPC(ctx, id, contextRPCURL("prune_expired_codex_session_agents"), map[string]any{})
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
	}, func(ctx context.Context, _ *mcp.CallToolRequest, input agentSessionDescribeInput) (*mcp.CallToolResult, any, error) {
		id, err := identityFrom(ctx)
		if err != nil {
			return nil, nil, err
		}
		sessionRef := mcpPresenceSessionRef(ctx)
		if sessionRef == "" {
			return nil, nil, errors.New("an initialized MCP session is required")
		}
		if err := publishMCPSessionPresence(ctx, id, sessionRef, input.DisplayName, input.ActivityCategory); err != nil {
			return nil, nil, err
		}
		return nil, map[string]any{"published": true, "organizationRef": id.Tenant}, nil
	})
}
