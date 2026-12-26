package main

import (
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

const supabaseIssuer = "https://db-rw.re8ch.com/auth/v1"

type identity struct {
	Subject          string
	Token            string
	Tenant           string
	OrganizationRef  string
	RuntimeTenantRef string
	Role             string
	DefaultNamespace string
	HostingMode      string
	BYOCAllowed      bool
	NativeAccess     bool
	Service          bool
	PlatformAdmin    bool
	AccessStatus     string
	RecoveryAction   string
}

type identityKey struct{}

var errInvalidToken = errors.New("invalid bearer token")
var errIdentityUnavailable = errors.New("identity authority unavailable")
var errTenantUnassigned = errors.New("active runtime tenant unavailable")

func identityFrom(ctx context.Context) (identity, error) {
	value, ok := ctx.Value(identityKey{}).(identity)
	if !ok || value.Service || value.Subject == "" || value.Tenant == "" {
		return identity{}, errors.New("an authenticated tenant member is required")
	}
	return value, nil
}

// ownerScopedIdentityFrom is for tools whose storage is keyed by the verified
// Supabase organization. A shared runtime class is never a data ownership key.
func ownerScopedIdentityFrom(ctx context.Context) (identity, error) {
	id, ok := ctx.Value(identityKey{}).(identity)
	if !ok || id.Service || id.Subject == "" {
		return identity{}, errors.New("an authenticated tenant member is required")
	}
	if id.Tenant != "" {
		return id, nil
	}
	if id.RuntimeTenantRef != "personal-standard" || !strings.HasPrefix(id.OrganizationRef, "personal-") {
		return identity{}, errors.New("an authorized Personal organization is required")
	}
	id.Tenant = id.OrganizationRef
	return id, nil
}

type jwtClaims struct {
	Issuer    string `json:"iss"`
	Audience  string `json:"aud"`
	Subject   string `json:"sub"`
	Expires   int64  `json:"exp"`
	SessionID string `json:"session_id"`
}

type platformAdminDecision struct {
	allowed bool
	retryAt time.Time
}

const (
	// platformAdminDecisionTTL bounds how long a successful PlatformAdmin
	// decision is cached before it is re-verified. Without it a successful
	// decision was trusted for the whole login session, so a later revocation
	// of admin membership was not honored until the session ended (red-team F3).
	platformAdminDecisionTTL = 45 * time.Second
	// platformAdminErrorRetry is the backoff before retrying after a failed
	// membership lookup.
	platformAdminErrorRetry = 30 * time.Second
)

// Cache the organization decision for this verified login session. A bearer
// fingerprint is used for tokens without a session_id claim.
func (s *server) platformAdminForSession(ctx context.Context, bearer, subject string) bool {
	claims, err := decodeClaims(bearer)
	if err != nil || claims.Subject != subject {
		return false
	}
	session := claims.SessionID
	if session == "" {
		session = bearer
	}
	key := fmt.Sprintf("%x", sha256.Sum256([]byte(subject+"\x00"+session)))
	s.platformAdminMu.Lock()
	decision, found := s.platformAdminSessions[key]
	s.platformAdminMu.Unlock()
	if found && (decision.retryAt.IsZero() || time.Now().Before(decision.retryAt)) {
		return decision.allowed
	}
	allowed, lookupErr := currentPlatformAdmin(ctx, bearer)
	decision = platformAdminDecision{allowed: allowed && lookupErr == nil}
	if lookupErr != nil {
		decision.retryAt = time.Now().Add(platformAdminErrorRetry)
	} else {
		// Bound a successful decision so a later membership change (e.g. admin
		// revocation) is re-checked instead of trusted for the whole session.
		decision.retryAt = time.Now().Add(platformAdminDecisionTTL)
	}
	s.platformAdminMu.Lock()
	if s.platformAdminSessions == nil {
		s.platformAdminSessions = make(map[string]platformAdminDecision)
	}
	if _, exists := s.platformAdminSessions[key]; !exists {
		if len(s.platformAdminOrder) >= 2048 {
			delete(s.platformAdminSessions, s.platformAdminOrder[0])
			s.platformAdminOrder = s.platformAdminOrder[1:]
		}
		s.platformAdminOrder = append(s.platformAdminOrder, key)
	}
	s.platformAdminSessions[key] = decision
	s.platformAdminMu.Unlock()
	return decision.allowed
}

func decodeClaims(token string) (jwtClaims, error) {
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return jwtClaims{}, errors.New("invalid JWT")
	}
	raw, err := base64.RawURLEncoding.DecodeString(parts[1])
	if err != nil {
		return jwtClaims{}, err
	}
	var claims jwtClaims
	if err = json.Unmarshal(raw, &claims); err != nil {
		return jwtClaims{}, err
	}
	if claims.Issuer != supabaseIssuer || claims.Audience != "authenticated" || claims.Subject == "" || claims.Expires <= time.Now().Unix() {
		return jwtClaims{}, errors.New("invalid JWT claims")
	}
	return claims, nil
}

func serviceToken(token string) bool {
	secret := os.Getenv("SERVICE_API_TOKEN")
	return secret != "" && subtle.ConstantTimeCompare([]byte(token), []byte(secret)) == 1
}

func (s *server) authenticate(ctx context.Context, bearer, selected string) (resolved identity, authErr error) {
	ctx, finishDiagnostic := diagnosticPhase(ctx, "identity.resolve")
	defer func() { finishDiagnostic(authErr) }()
	if serviceToken(bearer) {
		return identity{Subject: "service:litellm", Service: true}, nil
	}
	if selected != "" && !tenantName.MatchString(selected) {
		return identity{}, errors.New("invalid bearer token or tenant selection")
	}
	// Collapse only in-flight verification for the same token and selector. The
	// result is never cached: a subsequent request must observe a changed active
	// organization, membership, or revoked login session immediately.
	key := fmt.Sprintf("%x", sha256.Sum256([]byte(selected+"\x00"+bearer)))
	result := s.authFlights.DoChan(key, func() (any, error) {
		// One disconnected caller must not cancel verification for all callers
		// waiting on the same login. Keep an independent, bounded deadline.
		verificationCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 20*time.Second)
		defer cancel()
		return s.authenticateUncoalesced(verificationCtx, bearer, selected)
	})
	select {
	case <-ctx.Done():
		return identity{}, ctx.Err()
	case completed := <-result:
		id := completed.Val.(identity)
		if completed.Err != nil {
			return id, completed.Err
		}
		// The managed standing-grant decision is deliberately outside the
		// in-flight collapse: every native request observes revocation/expiry.
		if retiredCenturion[id.Subject] {
			if !centurionMember(id) {
				return identity{}, errors.New("Centurion tenant resolution denied")
			}
			return id, nil
		}
		if err := managedAdminAgentAdmission(ctx, bearer, id); err != nil {
			return identity{}, err
		}
		return id, nil
	}
}

func (s *server) authenticateUncoalesced(ctx context.Context, bearer, selected string) (identity, error) {
	id, err := s.verifySupabase(ctx, bearer)
	if err != nil {
		if errors.Is(err, errIdentityUnavailable) {
			return identity{}, err
		}
		return identity{}, fmt.Errorf("%w: %v", errInvalidToken, err)
	}
	if retiredCenturion[id.Subject] {
		if selected == "admin" || id.Service || id.PlatformAdmin {
			return identity{}, errors.New("Centurion cannot enter the platform admin context")
		}
	} else if managedAdminAgentSubjects[id.Subject] {
		if selected != "" && selected != "admin" && selected != "re8ch" {
			return identity{}, errInvalidToken
		}
		// Canonical Agents never enter an auto-entitlement session resolver
		// before the explicit managed grant has been sealed.
		probe := id
		probe.Tenant = "admin"
		probe.OrganizationRef = "admin"
		probe.RuntimeTenantRef = "admin"
		if err := managedAdminAgentAdmission(ctx, bearer, probe); err != nil {
			return identity{}, err
		}
	}
	controlURL := strings.TrimRight(os.Getenv("TENANT_CONTROL_URL"), "/")
	secret := os.Getenv("TENANT_CLAIM_SERVICE_TOKEN")
	if controlURL == "" || secret == "" {
		return identity{}, fmt.Errorf("%w: tenant authorizer configuration unavailable", errIdentityUnavailable)
	}
	payload, _ := json.Marshal(map[string]string{"tenantRef": selected, "accessToken": bearer})
	resolve, err := http.NewRequestWithContext(ctx, http.MethodPost, controlURL+"/v1/resolve-supabase", strings.NewReader(string(payload)))
	if err != nil {
		return identity{}, err
	}
	resolve.Header.Set("Content-Type", "application/json")
	resolve.Header.Set("X-Tenant-Caller", "tenant")
	resolve.Header.Set("X-Tenant-Service-Token", secret)
	client := &http.Client{Timeout: 8 * time.Second, Transport: tracedInfrastructureTransport(http.DefaultTransport, controlURL, "identity.tenant_authorizer.http")}
	response2, err := client.Do(resolve)
	if err != nil {
		return identity{}, fmt.Errorf("%w: tenant authorizer: %v", errIdentityUnavailable, err)
	}
	defer response2.Body.Close()
	if retiredCenturion[id.Subject] && (response2.StatusCode == http.StatusForbidden || response2.StatusCode == http.StatusNotFound) {
		return identity{}, errors.New("active Centurion membership required")
	}
	if response2.StatusCode != http.StatusOK {
		if response2.StatusCode == http.StatusForbidden || response2.StatusCode == http.StatusNotFound {
			var denied struct {
				Error string `json:"error"`
			}
			_ = json.NewDecoder(io.LimitReader(response2.Body, 65536)).Decode(&denied)
			id.AccessStatus, id.RecoveryAction = "personal_provisioning", "sign in again to provision or restore the Personal organization"
			switch {
			case denied.Error == "active tenant definition is unavailable":
				id.AccessStatus, id.RecoveryAction = "tenant_definition_unavailable", "ask the cluster administrator to verify the selected organization's runtime tenant definition and lifecycle"
			case strings.Contains(denied.Error, "selection is unavailable"):
				id.AccessStatus, id.RecoveryAction = "selection_required", "select an active organization in User Hub or with tenant_organization_context_select"
			case strings.Contains(denied.Error, "not active for this account"):
				id.AccessStatus, id.RecoveryAction = "selection_required", "remove the stale X-RE8CH-Tenant header or select that organization first"
			case strings.Contains(denied.Error, "tenant is not active"), strings.Contains(denied.Error, "organization is not active"):
				id.AccessStatus, id.RecoveryAction = "organization_inactive", "ask an organization administrator to reactivate the organization"
			case strings.Contains(denied.Error, "not active"), strings.Contains(denied.Error, "suspended"):
				id.AccessStatus, id.RecoveryAction = "membership_inactive", "select an active organization or ask its owner to restore membership"
			}
			return id, errTenantUnassigned
		}
		return identity{}, fmt.Errorf("%w: tenant authorizer returned HTTP %d", errIdentityUnavailable, response2.StatusCode)
	}
	var membership struct {
		Tenant           string `json:"tenantRef"`
		RuntimeTenantRef string `json:"runtimeTenantRef"`
		Role             string `json:"role"`
		DefaultNamespace string `json:"defaultNamespace"`
		HostingMode      string `json:"hostingMode"`
		BYOCAllowed      *bool  `json:"byocAllowed"`
		NativeAccess     *bool  `json:"nativeAccess"`
	}
	if err = json.NewDecoder(io.LimitReader(response2.Body, 65536)).Decode(&membership); err != nil {
		return identity{}, err
	}
	if !tenantName.MatchString(membership.Tenant) || (selected != "" && selected != membership.Tenant) || membership.DefaultNamespace == "" || (membership.Role != "viewer" && membership.Role != "operator" && membership.Role != "admin") {
		return identity{}, errors.New("tenant authorizer returned an invalid context")
	}
	if membership.RuntimeTenantRef == "" {
		membership.RuntimeTenantRef = membership.Tenant
	}
	if !tenantName.MatchString(membership.RuntimeTenantRef) {
		return identity{}, errors.New("tenant authorizer returned an invalid runtime class")
	}
	id.OrganizationRef, id.RuntimeTenantRef = membership.Tenant, membership.RuntimeTenantRef
	id.HostingMode = membership.HostingMode
	if id.HostingMode == "" {
		id.HostingMode = "platform-managed"
	}
	// Older tenant-control versions did not return these policy fields. Keep
	// their historical behavior during a rolling rollout; reviewed Tenant CRs
	// become authoritative as soon as the new controller is serving traffic.
	id.BYOCAllowed, id.NativeAccess = true, true
	if membership.BYOCAllowed != nil {
		id.BYOCAllowed = *membership.BYOCAllowed
	}
	if membership.NativeAccess != nil {
		id.NativeAccess = *membership.NativeAccess
	}
	if membership.RuntimeTenantRef != membership.Tenant {
		if membership.RuntimeTenantRef != "personal-standard" || !strings.HasPrefix(membership.Tenant, "personal-") {
			return identity{}, errors.New("tenant authorizer returned an unsupported shared class")
		}
		// The logical Personal organization remains the resource ownership key.
		// The controller maps it to an owner namespace under the shared class.
		id.Tenant, id.Role, id.DefaultNamespace = membership.Tenant, membership.Role, membership.DefaultNamespace
		id.AccessStatus = "ready"
		return id, nil
	}
	id.Tenant, id.Role, id.DefaultNamespace = membership.Tenant, membership.Role, membership.DefaultNamespace
	id.AccessStatus = "ready"
	// Resolve platform administration independently from the active application
	// tenant. The membership RPC proves the separate Admin-organization grant;
	// the active tenant continues to scope ordinary resource operations.
	if retiredCenturion[id.Subject] {
		// my_tenant_runtime_contexts maps ordinary members to operator.
		// Centurion receives only viewer capabilities on this transport.
		if id.Tenant == "re8ch" && id.Role == "operator" {
			id.Role = "viewer"
		}
		if !centurionMember(id) {
			return identity{}, errors.New("Centurion membership differs")
		}
		return id, nil
	}
	if os.Getenv("PLATFORM_SESSION_URL") == "" || managedAdminAgentSubjects[id.Subject] {
		id.PlatformAdmin = s.platformAdminForSession(ctx, bearer, id.Subject)
	}
	return id, nil
}

func (s *server) verifySupabase(ctx context.Context, bearer string) (verified identity, verificationErr error) {
	ctx, finishDiagnostic := diagnosticPhase(ctx, "identity.verify_session")
	defer func() { finishDiagnostic(verificationErr) }()
	if bearer == "" || len(bearer) > 16384 {
		return identity{}, errors.New("invalid bearer token")
	}
	claims, err := decodeClaims(bearer)
	if err != nil {
		return identity{}, err
	}
	if endpoint := os.Getenv("PLATFORM_SESSION_URL"); endpoint != "" && !managedAdminAgentSubjects[claims.Subject] {
		return verifyPlatformSession(ctx, endpoint, bearer, claims)
	}
	userURL := os.Getenv("SUPABASE_USER_URL")
	if userURL == "" {
		userURL = "http://supabase-identity-auth.supabase-identity.svc:9999/user"
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, userURL, nil)
	if err != nil {
		return identity{}, err
	}
	req.Header.Set("Authorization", "Bearer "+bearer)
	req.Header.Set("Accept", "application/json")
	client := &http.Client{Timeout: 5 * time.Second, Transport: tracedInfrastructureTransport(http.DefaultTransport, userURL, "identity.gotrue.http")}
	var response *http.Response
	for attempt := 0; attempt < 2; attempt++ {
		response, err = client.Do(req.Clone(ctx))
		if err != nil {
			if attempt == 0 {
				continue
			}
			return identity{}, fmt.Errorf("%w: GoTrue user lookup: %v", errIdentityUnavailable, err)
		}
		if response.StatusCode != http.StatusTooManyRequests && response.StatusCode < http.StatusInternalServerError {
			break
		}
		response.Body.Close()
		response = nil
	}
	if response == nil {
		return identity{}, fmt.Errorf("%w: GoTrue user lookup failed", errIdentityUnavailable)
	}
	defer response.Body.Close()
	diagnosticHTTPStatus(ctx, response.StatusCode)
	if response.StatusCode == http.StatusTooManyRequests || response.StatusCode >= http.StatusInternalServerError {
		return identity{}, fmt.Errorf("%w: GoTrue returned HTTP %d", errIdentityUnavailable, response.StatusCode)
	}
	if response.StatusCode != http.StatusOK {
		return identity{}, errors.New("GoTrue rejected bearer token")
	}
	var user struct {
		ID          string `json:"id"`
		IsAnonymous bool   `json:"is_anonymous"`
	}
	if err = json.NewDecoder(io.LimitReader(response.Body, 65536)).Decode(&user); err != nil || user.ID != claims.Subject || user.IsAnonymous {
		return identity{}, errors.New("GoTrue subject mismatch")
	}
	return identity{Subject: user.ID, Token: bearer}, nil
}

// Auth Gateway replaces the direct GoTrue read in shared-session mode. It
// verifies the bearer and reads a durable decision; it does not reevaluate
// membership or require a second authentication step for each tool call.
func verifyPlatformSession(ctx context.Context, endpoint, bearer string, claims jwtClaims) (identity, error) {
	if claims.SessionID == "" {
		return identity{}, errors.New("authenticated login session required")
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return identity{}, err
	}
	req.Header.Set("Authorization", "Bearer "+bearer)
	req.Header.Set("Accept", "application/json")
	client := &http.Client{Timeout: 5 * time.Second, Transport: tracedInfrastructureTransport(http.DefaultTransport, endpoint, "identity.session_authority.http"), CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return identity{}, fmt.Errorf("%w: platform session authority request: %v", errIdentityUnavailable, err)
	}
	defer resp.Body.Close()
	if resp.StatusCode >= 500 || resp.StatusCode == 429 {
		return identity{}, fmt.Errorf("%w: platform session authority returned HTTP %d", errIdentityUnavailable, resp.StatusCode)
	}
	if resp.StatusCode != http.StatusOK {
		return identity{}, errors.New("session authority rejected bearer")
	}
	var grant struct {
		Subject       string `json:"subject"`
		SessionID     string `json:"sessionId"`
		PlatformAdmin bool   `json:"platformAdmin"`
	}
	if json.NewDecoder(io.LimitReader(resp.Body, 65536)).Decode(&grant) != nil || grant.Subject != claims.Subject || grant.SessionID != claims.SessionID {
		return identity{}, errors.New("session authority returned a mismatched identity")
	}
	return identity{Subject: grant.Subject, Token: bearer, PlatformAdmin: grant.PlatformAdmin}, nil
}
