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
		data, err := agentProductCall(ctx, id, "GET", "/v1/agents", nil)
		if err != nil {
			return nil, nil, err
		}
		var directory map[string]any
		if json.Unmarshal(data, &directory) != nil || directory["organizationRef"] != id.Tenant {
			return nil, nil, errors.New("invalid 8i Agent Directory response")
		}
		if _, ok := directory["agents"].([]any); !ok {
			return nil, nil, errors.New("invalid 8i Agent Directory response")
		}
		return nil, directory, nil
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
