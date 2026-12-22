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

// The ten migrated identities retain the legacy custody exclusions. They must
// authenticate against GoTrue and resolve live viewer membership on each call.
var retiredCenturion = map[string]bool{
	"89231e9b-a323-4034-80a3-c04e068269f7": true,
	"684ba73e-9b76-4304-a596-b1b79369503c": true,
	"c0205824-f743-4fb2-829e-fc5787c37332": true,
	"01c1f48a-4dbb-41c3-b40f-91eaf95601d3": true,
	"a5881e3d-c8ca-4662-9d0f-bd41b3e79dcd": true,
	"789281c2-4061-4e77-b9fd-39d7cec19a86": true,
	"45904ee8-df18-48f2-b5aa-0366a8631a47": true,
	"c5eb8c4e-b5df-4fdb-85d8-ef0efabe1f82": true,
	"719d72b1-ce78-467a-9cdf-76c852ebf379": true,
	"8336188a-26d4-4f98-98e8-04a4afda6bd3": true,
}

func centurionMember(id identity) bool {
	if !retiredCenturion[id.Subject] || id.Service || id.PlatformAdmin ||
		id.OrganizationRef != id.Tenant || id.AccessStatus != "ready" || id.DefaultNamespace == "" {
		return false
	}
	if id.Tenant == "personal-"+id.Subject {
		return (id.RuntimeTenantRef == "personal-standard" || id.RuntimeTenantRef == id.Tenant) &&
			(id.Role == "admin" || id.Role == "operator" || id.Role == "viewer")
	}
	return id.Tenant == "re8ch" && id.RuntimeTenantRef == id.Tenant && id.Role == "viewer"
}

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
	"53c76433-43ad-48da-9638-2d2ccc40d41e": true,
	"e4b90703-61bf-48b2-9ee9-31a7ef6ab33a": true,
	"8d212a25-9af2-4919-b929-06fa46f56908": true,
	"53f72ff6-8d58-4613-8fa2-267ffc473613": true,
	"e252f7e8-736d-4403-9e45-159e9f973a94": true,
	"9a232d7f-73b1-4756-8010-8a550dfca2f2": true,
	"663a877a-17ef-4cb6-9a57-b1745ced5d1a": true,
	"4601b856-91c6-4b12-a0cb-f46a0b8fc664": true,
	"3079dbb3-65d6-416f-bc87-cbabfa98bc2b": true,
	"2318e13a-4d0b-4271-8572-b85427319106": true,
	"9a742347-9c25-4e1b-b14b-1bb17ef12826": true,
	"aad4aa19-8ac3-468b-bc4d-f8ea4f343a42": true,
	"32b00a7b-3f51-4b94-8c51-427eb1e0b630": true,
	"882fecf0-ef14-4943-82ad-5f273f6bb34e": true,
	"1198ff79-922f-4da1-883f-939416417a7d": true,
	"2257ac55-eea5-4c4c-b588-2bf2becc57b1": true,
	"8e9bf3ec-c074-4a60-b9ee-1bb3e141095f": true,
	"bde3541c-e5c8-46f8-bef4-ee50323b513b": true,
	"a6bf7220-366e-48ff-8811-0d384ce44435": true,
	"da9b766f-d7ef-4e24-b8cd-d0fd621002bd": true,
	"5629889e-ecc9-46bb-a1dc-03d3c20ccb84": true,
	"7d90ffc8-5d31-44fa-b171-04ffed41a5a6": true,
	"2e3a41be-717b-48d2-a412-9800300f483f": true,
	"1bb181a5-983e-49b4-878c-315e00a93f4c": true,
	"ce5d883e-fc0b-428e-8ce3-0ffcd2a4417e": true,
	"29cb13f5-3882-4f3e-9c8a-6ff42c0f2e15": true,
	"7d0c36be-2526-4ba4-900d-fc010c19cc97": true,
	"76debf5c-859b-4e92-b121-50b227b639df": true,
	"e251e90b-8d2e-4fb4-90e2-5bf4d8772397": true,
	"becefce0-49b9-4dc5-989c-00281921a2cf": true,
	"006c9638-a8bc-4ddb-995d-853288814398": true,
	"e1bdb5cb-2417-4589-8877-b79087792ada": true,
	"6112af64-dd14-42a9-bf5d-0b0582d0c81d": true,
	"4079f1c2-69e0-4e1e-bcb8-e48bf5508810": true,
	"cf4a3106-80cd-4a98-814b-1528321e6dd4": true,
	"3a233810-2bb7-4b12-b067-cf1e48a98790": true,
	"841dd715-ce7e-4fdb-a12b-53fbe2b81504": true,
	"5cf84315-fc6e-4541-a5a8-451452e7aa2e": true,
	"3937f458-6105-4a6e-b00a-49344eea101e": true,
	"91896375-c96a-473b-9d49-6e73c33ec34b": true,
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
