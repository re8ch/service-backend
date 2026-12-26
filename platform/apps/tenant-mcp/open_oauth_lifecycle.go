package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type oauthLifecycleInput struct {
	ApplicationID  string `json:"applicationId"`
	Lifecycle      string `json:"lifecycle"`
	Apply          bool   `json:"apply,omitempty"`
	PlanHash       string `json:"planHash,omitempty"`
	IdempotencyKey string `json:"idempotencyKey"`
}

type oauthLifecycleApplication struct {
	ID        string `json:"application_id"`
	Owner     string `json:"owner_org_ref"`
	Lifecycle string `json:"lifecycle"`
}

var oauthLifecycleRejectionCode = regexp.MustCompile(`^(?:[0-9A-Z]{5}|PGRST[0-9]{3})$`)

func oauthLifecycleRejection(resp *http.Response) error {
	// Native error text and headers may contain confidential material. Only the
	// numeric HTTP status and a bounded, syntactically valid code may cross MCP.
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 4097))
	var rejection struct {
		Code string `json:"code"`
	}
	if err == nil && len(raw) <= 4096 {
		decoder := json.NewDecoder(bytes.NewReader(raw))
		if decoder.Decode(&rejection) == nil && decoder.Decode(new(any)) == io.EOF && oauthLifecycleRejectionCode.MatchString(rejection.Code) {
			return fmt.Errorf("OAuth lifecycle operation rejected (HTTP %d; code %s)", resp.StatusCode, rejection.Code)
		}
	}
	return fmt.Errorf("OAuth lifecycle operation rejected (HTTP %d)", resp.StatusCode)
}

func oauthLifecycleRPC(ctx context.Context, token, operation string, input, output any) error {
	base, err := openOAuthBase()
	if err != nil {
		return err
	}
	raw, err := json.Marshal(input)
	if err != nil {
		return errors.New("invalid OAuth lifecycle request")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, base+"/rpc/"+operation, bytes.NewReader(raw))
	if err != nil {
		return errors.New("invalid OAuth lifecycle authority")
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept", "application/json")
	client := *openOAuthHTTPClient
	client.CheckRedirect = func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }
	resp, err := client.Do(req)
	if err != nil {
		return errors.New("OAuth lifecycle authority unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return oauthLifecycleRejection(resp)
	}
	decoder := json.NewDecoder(io.LimitReader(resp.Body, 1<<20))
	if decoder.Decode(output) != nil || decoder.Decode(new(any)) != io.EOF {
		return errors.New("invalid OAuth lifecycle response")
	}
	return nil
}

func oauthLifecycleRead(ctx context.Context, id identity, org, applicationID string) (oauthLifecycleApplication, error) {
	var apps []oauthLifecycleApplication
	if err := oauthLifecycleRPC(ctx, id.Token, "my_oauth_applications", map[string]any{}, &apps); err != nil {
		return oauthLifecycleApplication{}, err
	}
	var found *oauthLifecycleApplication
	for _, app := range apps {
		if app.ID != applicationID {
			continue
		}
		if found != nil || app.Owner != org {
			return oauthLifecycleApplication{}, errors.New("OAuth application owner mismatch")
		}
		copy := app
		found = &copy
	}
	if found == nil {
		return oauthLifecycleApplication{}, errors.New("OAuth application is unavailable to the active organization")
	}
	if found.Lifecycle != "active" && found.Lifecycle != "suspended" {
		return oauthLifecycleApplication{}, errors.New("deleted or unsupported OAuth application lifecycle")
	}
	return *found, nil
}

func oauthLifecyclePlan(id identity, org string, in oauthLifecycleInput, current string) (string, error) {
	return canonicalHash(map[string]any{"tool": "oauth_application_lifecycle_set", "actor": id.Subject,
		"organizationRef": org, "applicationId": in.ApplicationID, "lifecycle": in.Lifecycle,
		"idempotencyKey": in.IdempotencyKey, "currentLifecycle": current})
}

func setOAuthApplicationLifecycle(ctx context.Context, in oauthLifecycleInput) (map[string]any, error) {
	id, err := ownerScopedIdentityFrom(ctx)
	if err != nil || id.Token == "" {
		return nil, errors.New("an authenticated human organization member is required")
	}
	org := id.OrganizationRef
	if org == "" {
		org = id.Tenant
	}
	if !tenantName.MatchString(org) || !oauthApplicationID.MatchString(in.ApplicationID) ||
		(in.Lifecycle != "active" && in.Lifecycle != "suspended") || strings.TrimSpace(in.IdempotencyKey) != in.IdempotencyKey ||
		len(in.IdempotencyKey) < 8 || len(in.IdempotencyKey) > 128 {
		return nil, errors.New("exact application, active or suspended lifecycle, and 8 to 128 character idempotencyKey required")
	}
	current, err := oauthLifecycleRead(ctx, id, org, in.ApplicationID)
	if err != nil {
		return nil, err
	}
	hash, err := oauthLifecyclePlan(id, org, in, current.Lifecycle)
	if err != nil {
		return nil, err
	}
	result := map[string]any{"applicationId": in.ApplicationID, "ownerOrgRef": org, "currentLifecycle": current.Lifecycle,
		"lifecycle": in.Lifecycle, "idempotencyKey": in.IdempotencyKey, "planHash": hash, "applied": false, "credentialMaterialReturned": false}
	if !in.Apply {
		return result, nil
	}
	replay := false
	if in.PlanHash != hash {
		// The native RPC sets a state, not a durable operation key. Permit only the
		// exact reviewed request's two-state replay; never reconstruct deleted state.
		prior := "active"
		if in.Lifecycle == "active" {
			prior = "suspended"
		}
		priorHash, _ := oauthLifecyclePlan(id, org, in, prior)
		if current.Lifecycle != in.Lifecycle || in.PlanHash != priorHash {
			return nil, errors.New("apply requires the exact reviewed OAuth lifecycle plan")
		}
		replay = true
	}
	var changed struct {
		ID        string `json:"applicationId"`
		Owner     string `json:"ownerOrgRef"`
		Lifecycle string `json:"lifecycle"`
	}
	// Every retry calls the native RPC with the actual human bearer so current
	// membership/management rights are rechecked, even when already in that state.
	if err = oauthLifecycleRPC(ctx, id.Token, "set_oauth_application_lifecycle", map[string]any{
		"p_application_id": in.ApplicationID, "p_lifecycle": in.Lifecycle}, &changed); err != nil {
		return nil, err
	}
	if changed.ID != in.ApplicationID || changed.Owner != org || changed.Lifecycle != in.Lifecycle {
		return nil, errors.New("OAuth lifecycle acknowledgement mismatch")
	}
	readback, err := oauthLifecycleRead(ctx, id, org, in.ApplicationID)
	if err != nil || readback.Lifecycle != in.Lifecycle {
		return nil, errors.New("OAuth lifecycle readback did not confirm the requested state")
	}
	result["planHash"], result["applied"], result["nativeStateReplay"] = in.PlanHash, true, replay
	result["currentLifecycle"] = readback.Lifecycle
	return result, nil
}

func registerOAuthLifecycleTool(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{Name: "oauth_application_lifecycle_set", Description: "Preview or set one active-organization-owned OAuth application to active or suspended using your normal human session. Apply requires its exact planHash. Native membership and management rights are rechecked on every retry; returns metadata only.", Annotations: toolAnnotations("oauth_application_lifecycle_set")}, func(ctx context.Context, _ *mcp.CallToolRequest, in oauthLifecycleInput) (*mcp.CallToolResult, any, error) {
		result, err := setOAuthApplicationLifecycle(ctx, in)
		return nil, result, err
	})
}
