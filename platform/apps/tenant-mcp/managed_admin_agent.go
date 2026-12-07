package main

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"time"
)

// These are the canonical customer-managed accounts, never a caller-selected
// set or an inference from a display name. Their grants remain database-owned.
var managedAdminAgentSubjects = map[string]bool{
	"a5881e3d-c8ca-4662-9d0f-bd41b3e79dcd": true,
	"789281c2-4061-4e77-b9fd-39d7cec19a86": true,
	"01c1f48a-4dbb-41c3-b40f-91eaf95601d3": true,
	"684ba73e-9b76-4304-a596-b1b79369503c": true,
	"c0205824-f743-4fb2-829e-fc5787c37332": true,
	"45904ee8-df18-48f2-b5aa-0366a8631a47": true,
	"c5eb8c4e-b5df-4fdb-85d8-ef0efabe1f82": true,
	"8336188a-26d4-4f98-98e8-04a4afda6bd3": true,
	"89231e9b-a323-4034-80a3-c04e068269f7": true,
	"719d72b1-ce78-467a-9cdf-76c852ebf379": true,
}

type managedAdminAgentAuthorization struct {
	Authorized             *bool     `json:"authorized"`
	UserID                 string    `json:"userId"`
	SessionID              string    `json:"sessionId"`
	AuthorizationID        string    `json:"authorizationId"`
	Version                int64     `json:"version"`
	RuntimeUID             string    `json:"runtimeUID"`
	SandboxID              string    `json:"providerSandboxId"`
	SourceOrganization     string    `json:"organizationRef"`
	PrivilegedOrganization string    `json:"privilegedOrganizationRef"`
	Role                   string    `json:"role"`
	Expires                time.Time `json:"expiresAt"`
	GrantExpires           time.Time `json:"grantExpiresAt"`
	StandingGrantUntil     time.Time `json:"standingGrantUntil"`
}

func managedAdminAgentAdmission(ctx context.Context, bearer string, id identity) error {
	if !managedAdminAgentSubjects[id.Subject] {
		return nil
	}
	deny := errors.New("managed Agent authorization required")
	if id.Service || (id.Tenant != "admin" && id.Tenant != "re8ch") || id.OrganizationRef != id.Tenant || id.RuntimeTenantRef != id.Tenant {
		return deny
	}
	claims, err := decodeClaims(bearer)
	if err != nil || claims.Subject != id.Subject || !organizationUser.MatchString(claims.SessionID) {
		return deny
	}
	endpoint := os.Getenv("MANAGED_ADMIN_AGENT_AUTHORIZATION_URL")
	if endpoint == "" {
		endpoint = "http://supabase-identity-rest.supabase-identity.svc:3000/rpc/my_managed_admin_agent_authorization"
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return errIdentityUnavailable
	}
	req.Header.Set("Authorization", "Bearer "+bearer)
	req.Header.Set("Accept", "application/json")
	req.Header.Set("Accept-Profile", "api")
	req.Header.Set("Cache-Control", "no-store")
	client := &http.Client{Timeout: 5 * time.Second, Transport: tracedInfrastructureTransport(http.DefaultTransport, endpoint, "identity.managed_agent_authorization.http"), CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return errIdentityUnavailable
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return deny
	}
	var authorization managedAdminAgentAuthorization
	decoder := json.NewDecoder(io.LimitReader(resp.Body, 8192))
	decoder.DisallowUnknownFields()
	if decoder.Decode(&authorization) != nil || decoder.Decode(new(any)) != io.EOF {
		return deny
	}
	now := time.Now().UTC()
	if authorization.Authorized == nil || !*authorization.Authorized || authorization.UserID != claims.Subject || authorization.SessionID != claims.SessionID ||
		!organizationUser.MatchString(authorization.AuthorizationID) || authorization.Version < 1 || !organizationUser.MatchString(authorization.RuntimeUID) ||
		authorization.SandboxID == "" || len(authorization.SandboxID) > 128 ||
		authorization.SourceOrganization != "re8ch" || authorization.PrivilegedOrganization != "admin" || authorization.Role != "admin" ||
		!authorization.Expires.After(now) || !authorization.GrantExpires.After(now) || authorization.Expires.After(authorization.GrantExpires) || authorization.GrantExpires.After(now.Add(24*time.Hour)) || authorization.StandingGrantUntil.Before(authorization.GrantExpires) {
		return deny
	}
	return nil
}
