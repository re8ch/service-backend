package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"

	"github.com/modelcontextprotocol/go-sdk/jsonrpc"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const networkProductNativeTool = "network.product.delivery"

var networkInstallationRef = regexp.MustCompile(`^[a-z0-9][a-z0-9-]{0,62}$`)
var networkPlanDigest = regexp.MustCompile(`^[0-9a-f]{64}$`)
var networkJobRef = regexp.MustCompile(`^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$`)

type networkProductInput struct {
	InstallationRef string `json:"installationRef"`
	Phase           string `json:"phase"`
	RecipeRevision  string `json:"recipeRevision,omitempty"`
	ExpectedDigest  string `json:"expectedDigest,omitempty"`
	Approve         bool   `json:"approve,omitempty"`
	RequestID       string `json:"requestID,omitempty"`
	JobRef          string `json:"jobRef,omitempty"`
}

func networkProductArguments(in networkProductInput) (map[string]any, error) {
	if !networkInstallationRef.MatchString(in.InstallationRef) || (in.Phase != "plan" && in.Phase != "reconcile" && in.Phase != "start" && in.Phase != "status") {
		return nil, errors.New("an exact installationRef and plan/reconcile/start/status phase are required")
	}
	if (in.Phase == "start") != (in.RequestID != "") || (in.Phase == "status") != (in.JobRef != "") {
		return nil, errors.New("start requires requestID; status requires jobRef; other phases reject them")
	}
	args := map[string]any{"installationRef": in.InstallationRef, "phase": in.Phase}
	if in.RecipeRevision != "" {
		if in.Phase == "status" || !networkPlanDigest.MatchString(in.RecipeRevision) {
			return nil, errors.New("recipeRevision requires a customer plan or submission and an exact digest")
		}
		args["recipeRevision"] = in.RecipeRevision
	}
	if in.Phase == "plan" || in.Phase == "status" {
		if in.Approve || in.ExpectedDigest != "" {
			return nil, errors.New("plan does not accept execution approval")
		}
	} else {
		if !in.Approve || !networkPlanDigest.MatchString(in.ExpectedDigest) {
			return nil, errors.New("reconcile requires the reviewed digest and explicit approval")
		}
		args["approve"] = true
		args["expectedDigest"] = in.ExpectedDigest
	}
	if in.Phase == "start" {
		if !networkJobRef.MatchString(in.RequestID) {
			return nil, errors.New("requestID must be an exact UUID")
		}
		args["requestID"] = in.RequestID
	}
	if in.Phase == "status" {
		if !networkJobRef.MatchString(in.JobRef) {
			return nil, errors.New("jobRef must be an exact UUID")
		}
		args["jobRef"] = in.JobRef
	}
	return args, nil
}
func networkProductAdmin(ctx context.Context) (identity, error) {
	id, err := platformIdentity(ctx)
	if err != nil {
		return identity{}, err
	}
	if id.Tenant != "admin" {
		return identity{}, errors.New("the active organization must be Re8ch Admin")
	}
	return id, nil
}
func networkProductError(err error) *mcp.CallToolResult {
	var rpc *jsonrpc.Error
	if !errors.As(err, &rpc) {
		return nil
	}
	var data struct {
		Code      string `json:"code"`
		Retryable bool   `json:"retryable"`
	}
	if json.Unmarshal(rpc.Data, &data) != nil {
		return nil
	}
	switch data.Code {
	case "NETWORK_PRODUCT_UNCONFIGURED", "NETWORK_PRODUCT_BINDING_INVALID", "NETWORK_PRODUCT_TARGET_CHANGED", "NETWORK_PRODUCT_FAILED", "NETWORK_PRODUCT_OUTCOME_UNKNOWN", "PLAN_DIGEST_CHANGED", "APPROVAL_REQUIRED", "INVALID_ARGUMENT", "AUTHORIZATION_DENIED":
		// Preserve the typed upstream outcome without arbitrary error data or credentials.
		value := map[string]any{"code": data.Code, "retryable": data.Retryable}
		return &mcp.CallToolResult{IsError: true, StructuredContent: value, Content: []mcp.Content{&mcp.TextContent{Text: data.Code}}}
	}
	return nil
}
func networkProductAudit(result *mcp.CallToolResult, id identity, in networkProductInput) {
	if result.Meta == nil {
		result.Meta = mcp.Meta{}
	}
	result.Meta["re8ch.com/network-product"] = map[string]any{"actorRef": "sha256:" + sha256Hex(id.Subject), "organizationRef": id.Tenant, "nativeTool": networkProductNativeTool, "installationRef": in.InstallationRef, "phase": in.Phase}
}
func (s *server) registerNetworkProductTools(ms *mcp.Server, id identity) {
	// Service credentials discover schema; invocation requires a human active Admin.
	if !id.Service && (!id.PlatformAdmin || id.Tenant != "admin") {
		return
	}
	mcp.AddTool(ms, &mcp.Tool{Name: "platform_network_product_capabilities", Description: "Read only the independent network product's exact native operation definition and hashes through the provider-held authenticated backend. Human Re8ch Admin required; no credentials or installation bindings returned.", Annotations: toolAnnotations("platform_network_product_capabilities")}, func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
		if _, err := networkProductAdmin(ctx); err != nil {
			return nil, nil, err
		}
		value, err := s.networkProductCapabilities(ctx)
		return nil, value, err
	})
	mcp.AddTool(ms, &mcp.Tool{Name: "platform_network_product_delivery", Description: "Plan, submit an idempotent native delivery, or read its durable job status. Start requires requestID, exact approved digest and approval; status requires jobRef. Human Re8ch Admin required. No endpoint, credentials or backend Kubernetes fallback.", Annotations: toolAnnotations("platform_network_product_delivery"), InputSchema: json.RawMessage(`{"type":"object","properties":{"installationRef":{"type":"string","pattern":"^[a-z0-9][a-z0-9-]{0,62}$"},"phase":{"type":"string","enum":["plan","reconcile","start","status"]},"recipeRevision":{"type":"string","pattern":"^[0-9a-f]{64}$"},"expectedDigest":{"type":"string","pattern":"^[0-9a-f]{64}$"},"approve":{"type":"boolean"},"requestID":{"type":"string","pattern":"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"},"jobRef":{"type":"string","pattern":"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"}},"required":["installationRef","phase"],"additionalProperties":false}`)}, func(ctx context.Context, _ *mcp.CallToolRequest, in networkProductInput) (*mcp.CallToolResult, any, error) {
		caller, err := networkProductAdmin(ctx)
		if err != nil {
			return nil, nil, err
		}
		args, err := networkProductArguments(in)
		if err != nil {
			return nil, nil, err
		}
		result, err := callNativePlatformTool(ctx, s, networkProductNativeTool, args)
		if err != nil {
			result = networkProductError(err)
			if result == nil {
				return nil, nil, fmt.Errorf("native network product request failed: %w", err)
			}
		}
		networkProductAudit(result, caller, in)
		return result, nil, nil
	})
}

func (s *server) networkProductCapabilities(ctx context.Context) (_ map[string]any, err error) {
	ctx, finish := diagnosticPhase(ctx, "platform.native")
	defer func() { finish(err) }()
	value, err := s.moduleRegistry().call(ctx, "native", func(session *mcp.ClientSession) (any, error) { return session.ListTools(ctx, &mcp.ListToolsParams{}) })
	if err != nil {
		return nil, err
	}
	listed, ok := value.(*mcp.ListToolsResult)
	if !ok {
		return nil, errors.New("native backend returned invalid discovery")
	}
	for _, tool := range listed.Tools {
		if tool.Name != networkProductNativeTool {
			continue
		}
		definition, err := json.Marshal(tool)
		if err != nil {
			return nil, err
		}
		schema, err := json.Marshal(tool.InputSchema)
		if err != nil {
			return nil, err
		}
		return map[string]any{"nativeTool": networkProductNativeTool, "available": true, "authenticatedBackend": true, "definitionSHA256": "sha256:" + sha256Hex(string(definition)), "schemaSHA256": "sha256:" + sha256Hex(string(schema)), "inputSchema": tool.InputSchema, "requiresInstallationBinding": true}, nil
	}
	return map[string]any{"nativeTool": networkProductNativeTool, "available": false, "authenticatedBackend": true}, nil
}
