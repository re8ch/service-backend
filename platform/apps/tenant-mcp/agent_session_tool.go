package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"github.com/modelcontextprotocol/go-sdk/mcp"
	"io"
	"net/http"
	"time"
)

func (s *server) registerAgentSessionTool(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{Name: "platform_agent_session_bootstrap", Description: "Plan or apply a bounded normal UserHub login session into one exact Agent-owned Cube Sandbox. Human platform administrator required. For ordinary re8ch Agents, use loginMethod one-time-link and preview before apply. The runtime and mailbox are resolved from live service instances. Explicit authorize, authorize-recover and authorize-revoke actions manage a bounded Admin-owner grant for a canonical RE8CH Agent; authorize uses one-time-link only. Explicit network-model-plan/apply/status bootstraps only the reviewed restricted model policy, with durable apply-once inspection. Returns custody metadata only; never accepts or returns passwords or session tokens.", Annotations: toolAnnotations("platform_agent_session_bootstrap")}, func(ctx context.Context, _ *mcp.CallToolRequest, in agentCustodyTarget) (*mcp.CallToolResult, any, error) {
		id, err := platformIdentity(ctx)
		if err != nil || id.Tenant != "admin" || id.Token == "" {
			return nil, nil, errors.New("human platform administrator required")
		}
		if manBootstrapAction(in.Action) {
			receipt, err := managedNetworkBootstrap(ctx, id, in)
			return nil, receipt, err
		}
		if _, managed := managedAdminAuthorizeAction(in.Action); managed {
			receipt, err := managedAdminAuthorize(ctx, id, in)
			return nil, receipt, err
		}
		return ordinarySessionBootstrap(ctx, id, in)
	})
}

func ordinarySessionBootstrap(ctx context.Context, id identity, in agentCustodyTarget) (*mcp.CallToolResult, any, error) {
	var err error
	if _, err = ordinaryCustodyTarget(ctx, in, in.Action != "revoke"); err != nil {
		return nil, nil, err
	}
	if in.Action != "" && in.Action != "revoke" && in.Action != "renew" {
		return nil, nil, errors.New("unsupported bootstrap action")
	}
	raw, _ := json.Marshal(in)
	req, _ := http.NewRequestWithContext(ctx, "POST", ordinaryBootstrapURL(ctx), bytes.NewReader(raw))
	req.Header.Set("Authorization", "Bearer "+id.Token)
	req.Header.Set("Content-Type", "application/json")
	client := &http.Client{Timeout: 90 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return nil, nil, errors.New("Agent session bootstrap unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		return nil, nil, errors.New("Agent session bootstrap rejected")
	}
	var receipt agentCustodyReceipt
	decoder := json.NewDecoder(io.LimitReader(resp.Body, 8192))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&receipt) != nil || decoder.Decode(new(any)) != io.EOF || receipt.Ref != "credential://agent-session/"+in.UID || len(receipt.PlanHash) != 64 || receipt.Expires.IsZero() {
		return nil, nil, errors.New("invalid custody receipt")
	}
	switch receipt.State {
	case "planned", "sealed", "revoked":
	default:
		return nil, nil, errors.New("unexpected custody state")
	}
	return nil, receipt, nil
}

// Only the dedicated receiver sets this context marker. The remote owner
// rechecks administrator authority and chooses the callback independently.
func ordinaryBootstrapURL(ctx context.Context) string {
	if independentReceiver(ctx) {
		return "https://api.re8ch.com/auth/v2/agent-session/independent-bootstrap"
	}
	return "https://api.re8ch.com/auth/v2/agent-session/bootstrap"
}
