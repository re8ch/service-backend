package main

import (
	"bytes"
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"time"
)

var managedAdminAuthorizeHTTP = &http.Client{Timeout: 90 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}

func managedAdminAuthorizeAction(action string) (string, bool) {
	switch action {
	case "authorize":
		return "", true
	case "authorize-revoke":
		return "revoke", true
	case "authorize-recover":
		return "recover", true
	default:
		return "", false
	}
}

type managedAdminPublicReceipt struct {
	State                 string    `json:"state"`
	PlanHash              string    `json:"planHash"`
	Ref                   string    `json:"custodyRef"`
	Expires               time.Time `json:"expiresAt"`
	Revision              string    `json:"revision,omitempty"`
	PreviousRevision      string    `json:"previousRevision,omitempty"`
	PreviousPlanHash      string    `json:"previousPlanHash,omitempty"`
	PreviousExpiresAt     time.Time `json:"previousExpiresAt,omitempty"`
	AuthorizationID       string    `json:"authorizationId"`
	Version               int64     `json:"version"`
	GrantExpires          time.Time `json:"grantExpiresAt"`
	AuthorizationPlanHash string    `json:"authorizationPlanHash"`
	RuntimeGeneration     string    `json:"runtimeGeneration"`
}

func managedHash(value string) bool {
	decoded, err := hex.DecodeString(value)
	return err == nil && len(decoded) == 32
}

func managedAdminAuthorize(ctx context.Context, id identity, in agentCustodyTarget) (managedAdminPublicReceipt, error) {
	bad := errors.New("managed Admin Agent authorization rejected")
	action, ok := managedAdminAuthorizeAction(in.Action)
	if !ok || id.Service || id.Tenant != "admin" || !id.PlatformAdmin || id.Token == "" || id.Subject == "" || managedAdminAgentSubjects[id.Subject] || id.Subject == in.UserID {
		return managedAdminPublicReceipt{}, bad
	}
	if !managedAdminAgentSubjects[in.UserID] || in.Tenant != "re8ch" || !in.Managed || in.LoginMethod != "one-time-link" || len(in.Key) < 16 || len(in.Key) > 128 {
		return managedAdminPublicReceipt{}, bad
	}
	if _, err := agentCustodyValidateTargetMode(ctx, in, action != "revoke"); err != nil {
		return managedAdminPublicReceipt{}, bad
	}
	in.Action = action
	raw, err := json.Marshal(in)
	if err != nil {
		return managedAdminPublicReceipt{}, bad
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, "https://api.re8ch.com/auth/v2/agent-session/authorize", bytes.NewReader(raw))
	if err != nil {
		return managedAdminPublicReceipt{}, bad
	}
	req.Header.Set("Authorization", "Bearer "+id.Token)
	req.Header.Set("Content-Type", "application/json")
	resp, err := managedAdminAuthorizeHTTP.Do(req)
	if err != nil {
		return managedAdminPublicReceipt{}, bad
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return managedAdminPublicReceipt{}, bad
	}
	var receipt managedAdminPublicReceipt
	decoder := json.NewDecoder(io.LimitReader(resp.Body, 8192))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&receipt) != nil || decoder.Decode(new(any)) != io.EOF || !organizationUser.MatchString(receipt.AuthorizationID) || receipt.Version < 1 || !managedPublicHashes(receipt) || receipt.Ref != "credential://agent-session/"+in.UID || receipt.Expires.IsZero() || receipt.GrantExpires.IsZero() || receipt.Expires.After(receipt.GrantExpires) || receipt.GrantExpires.After(time.Now().Add(24*time.Hour)) || receipt.RuntimeGeneration == "" || len(receipt.RuntimeGeneration) > 128 {
		return managedAdminPublicReceipt{}, bad
	}
	switch receipt.State {
	case "requested", "planned", "reserved", "login_started", "sealed", "revoking", "revoked", "cancelled", "expired", "recovery", "refreshing", "recovery_required":
	default:
		return managedAdminPublicReceipt{}, bad
	}
	return receipt, nil
}

func managedPublicHashes(r managedAdminPublicReceipt) bool {
	if managedHash(r.PlanHash) && managedHash(r.AuthorizationPlanHash) {
		return true
	}
	switch r.State {
	case "revoking", "revoked", "cancelled", "expired", "recovery":
		return r.PlanHash == "" && r.AuthorizationPlanHash == ""
	}
	return false
}
