package main

import (
	"context"
	"errors"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type toolPublicationDefinition struct {
	ToolRef          string   `json:"toolRef"`
	ProviderAudience string   `json:"providerAudience"`
	AllowedScopes    []string `json:"allowedScopes"`
	SourceRevision   string   `json:"sourceRevision"`
	ArtifactDigest   string   `json:"artifactDigest"`
}

type toolPublicationInput struct {
	Action          string                    `json:"action"`
	Definition      toolPublicationDefinition `json:"definition"`
	ExpectedVersion int64                     `json:"expectedVersion"`
	PlanHash        string                    `json:"planHash,omitempty"`
	IdempotencyKey  string                    `json:"idempotencyKey,omitempty"`
}

func (s *server) toolPublication(ctx context.Context, in toolPublicationInput) (map[string]any, error) {
	id, err := ownerScopedIdentityFrom(ctx)
	if err != nil {
		return nil, err
	}
	if id.Service || id.Token == "" || id.Tenant == "admin" || (id.Role != "operator" && id.Role != "admin") {
		return nil, errors.New("active organization publisher role required")
	}
	if err = requireActiveOrganization(ctx, id); err != nil {
		return nil, err
	}
	if in.Action != "plan" && in.Action != "apply" {
		return nil, errors.New("invalid publication action")
	}
	return controlRequestBody(ctx, id.Tenant, "/v1/tools/publications", map[string]any{
		"action": in.Action, "definition": in.Definition, "expectedVersion": in.ExpectedVersion,
		"planHash": in.PlanHash, "idempotencyKey": in.IdempotencyKey, "subjectToken": id.Token,
	})
}

func (s *server) registerToolPublication(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{Name: "tool_publication", Description: "Plan or publish a locked Stalwart tool revision owned by your verified active organization. Requires operator/admin role, exact preview hash and idempotency key. Publication returns metadata and never installs a provider or marks a binding Ready.", Annotations: toolAnnotations("tool_publication")}, func(ctx context.Context, _ *mcp.CallToolRequest, in toolPublicationInput) (*mcp.CallToolResult, any, error) {
		value, err := s.toolPublication(ctx, in)
		return nil, value, err
	})
}
