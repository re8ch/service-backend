package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"os"
	"sort"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const catalogAcceptanceResource = "https://catalog-runtime.service.re8ch.com/mcp"
const toolHiveCanaryResource = "https://tools.service.re8ch.com/tenant-native/toolhive-canary/mcp"

type catalogReleaseProbeReceipt struct {
	catalogSessionProbeReceipt
	ToolHiveCanary      *catalogSessionProbeReceipt `json:"toolHiveCanary,omitempty"`
	ToolHiveCanaryError string                      `json:"toolHiveCanaryError,omitempty"`
}

type catalogSessionProbeReceipt struct {
	Resource                   string `json:"resource"`
	OrganizationVerified       bool   `json:"organizationVerified"`
	AuthenticatedInvocation    bool   `json:"authenticatedInvocation"`
	AdminInvocationDenied      bool   `json:"adminInvocationDenied,omitempty"`
	ToolsSHA256                string `json:"toolsSha256"`
	ToolCount                  int    `json:"toolCount"`
	CredentialMaterialReturned bool   `json:"credentialMaterialReturned"`
}

func (s *server) registerCatalogSessionProbe(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{Name: "tenant_catalog_session_probe", Description: "Verify this authenticated organization's current session against the fixed Catalog resource. Performs only read-only MCP discovery and access-status calls; returns receipt metadata and never credentials.", Annotations: toolAnnotations("tenant_catalog_session_probe")}, func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
		id, err := identityFrom(ctx)
		if err != nil || id.Token == "" {
			return nil, nil, errors.New("an authenticated organization user session is required")
		}
		result, err := probeCatalogSession(ctx, id, catalogAcceptanceResource, http.DefaultTransport)
		if err != nil {
			return nil, result, err
		}
		receipt := catalogReleaseProbeReceipt{catalogSessionProbeReceipt: result}
		canary, canaryErr := probeCatalogSession(ctx, id, toolHiveCanaryResource, http.DefaultTransport)
		if canaryErr != nil {
			receipt.ToolHiveCanaryError = canaryErr.Error()
		} else {
			receipt.ToolHiveCanary = &canary
		}
		return nil, receipt, nil
	})
}

// The endpoint is a fixed server-owned resource. This helper is parameterized
// only for hermetic TLS tests; no caller can select a destination or credential.
func probeCatalogSession(ctx context.Context, id identity, endpoint string, base http.RoundTripper) (catalogSessionProbeReceipt, error) {
	receipt := catalogSessionProbeReceipt{Resource: endpoint}
	ctx, cancel := context.WithTimeout(ctx, 20*time.Second)
	defer cancel()
	client := mcp.NewClient(&mcp.Implementation{Name: "re8ch-catalog-session-probe", Version: "1"}, nil)
	httpClient := &http.Client{Timeout: 20 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }, Transport: platformAuthTransport{base: base, token: id.Token, header: "Authorization"}}
	session, err := client.Connect(ctx, &mcp.StreamableClientTransport{Endpoint: endpoint, HTTPClient: httpClient, DisableStandaloneSSE: true, MaxRetries: -1}, nil)
	if err != nil {
		return receipt, errors.New("Catalog authenticated session initialization failed")
	}
	defer session.Close()
	listed, err := session.ListTools(ctx, nil)
	if err != nil || listed.NextCursor != "" {
		return receipt, errors.New("Catalog discovery unavailable or incomplete")
	}
	names := make([]string, 0, len(listed.Tools))
	for _, tool := range listed.Tools {
		names = append(names, tool.Name)
	}
	sort.Strings(names)
	raw, _ := json.Marshal(names)
	hash := sha256.Sum256(raw)
	receipt.ToolsSHA256 = hex.EncodeToString(hash[:])
	receipt.ToolCount = len(names)
	statusTool, adminTool := "tenant_access_status", "platform_database_governance_inventory"
	if endpoint == toolHiveCanaryResource {
		// Accept only the exact fixed workload prefix, never an arbitrary suffix match.
		statusTool = catalogProbeToolName(names, statusTool)
		adminTool = catalogProbeToolName(names, adminTool)
		if statusTool == "" || adminTool == "" {
			return receipt, errors.New("ToolHive required organization verification tools are missing")
		}
	}
	result, err := session.CallTool(ctx, &mcp.CallToolParams{Name: statusTool, Arguments: map[string]any{}})
	if err != nil || result.IsError {
		return receipt, errors.New("Catalog read-only invocation failed")
	}
	raw, err = json.Marshal(result.StructuredContent)
	var status struct {
		Authenticated    bool   `json:"authenticated"`
		TenantAuthorized bool   `json:"tenantAuthorized"`
		OrganizationRef  string `json:"organizationRef"`
	}
	expected := id.OrganizationRef
	if expected == "" {
		expected = id.Tenant
	}
	if err != nil || json.Unmarshal(raw, &status) != nil || !status.Authenticated || !status.TenantAuthorized || status.OrganizationRef != expected {
		return receipt, errors.New("Catalog invocation did not confirm the current organization")
	}
	receipt.AuthenticatedInvocation = true
	receipt.OrganizationVerified = true
	if expected != "admin" {
		denied, err := session.CallTool(ctx, &mcp.CallToolParams{Name: adminTool, Arguments: map[string]any{}})
		if err != nil || !catalogAdminDenied(denied) {
			return receipt, errors.New("Catalog Admin denial was not verified")
		}
		receipt.AdminInvocationDenied = true
	}
	return receipt, nil
}

func catalogProbeToolName(names []string, name string) string {
	for _, candidate := range []string{name, "re8ch-catalog-runtime-backend_" + name} {
		for _, published := range names {
			if published == candidate {
				return candidate
			}
		}
	}
	return ""
}

func catalogAdminDenied(result *mcp.CallToolResult) bool {
	if result == nil || !result.IsError {
		return false
	}
	for _, content := range result.Content {
		if text, ok := content.(*mcp.TextContent); ok {
			message := strings.TrimSpace(text.Text)
			if message == "Admin database governance requires the active admin organization" || message == "platform admin membership required for this session" {
				return true
			}
		}
	}
	return false
}

// Opt-in release acceptance uses the already-published status tool, so an old
// connector tool snapshot can verify a new Catalog without credential export.
func appendCatalogSessionAcceptance(ctx context.Context, caller identity, status map[string]any) {
	if os.Getenv("CATALOG_SESSION_ACCEPTANCE") != "true" {
		return
	}
	result := map[string]any{"status": "failed", "credentialMaterialReturned": false}
	status["catalogAcceptance"] = result
	// Only the stable consumer entry may initiate this probe. The target cannot
	// initiate another probe, even if this mode is accidentally enabled there.
	if os.Getenv("PUBLIC_MCP_URL") != "https://tools.service.re8ch.com/tenant-native/mcp" || caller.Token == "" || caller.Service || caller.Tenant == "" || caller.Tenant == "admin" {
		result["reason"] = "acceptance requires a non-admin organization user at the stable consumer entry"
		return
	}
	receipt, err := probeCatalogSession(ctx, caller, catalogAcceptanceResource, http.DefaultTransport)
	if err != nil {
		result["reason"] = err.Error()
		return
	}
	result["status"] = "passed"
	result["receipt"] = receipt
}
