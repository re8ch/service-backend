package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"strings"
	"time"
)

const pgIdentityIssuer = "https://db-rw.re8ch.com/auth/v1"

var errIdentityUnavailable = errors.New("identity authority unavailable")

type identity struct {
	Subject string
	Tenant  string
	Role    string
}

type identityAuthority struct {
	client               *http.Client
	userURL, contextsURL string
}

func newIdentityAuthority(userURL, contextsURL string) (*identityAuthority, error) {
	for _, raw := range []string{userURL, contextsURL} {
		u, err := url.Parse(raw)
		if err != nil || u.Host == "" || u.User != nil || u.RawQuery != "" || u.Fragment != "" || (u.Scheme != "https" && !(u.Scheme == "http" && strings.HasSuffix(u.Hostname(), ".svc"))) {
			return nil, errors.New("reviewed identity authority URLs are required")
		}
	}
	return &identityAuthority{userURL: userURL, contextsURL: contextsURL, client: &http.Client{
		Timeout: 8 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse },
	}}, nil
}

func (a *identityAuthority) read(ctx context.Context, method, endpoint, bearer string, target any) error {
	var body io.Reader
	if method == http.MethodPost {
		body = strings.NewReader("{}")
	}
	req, err := http.NewRequestWithContext(ctx, method, endpoint, body)
	if err != nil {
		return errIdentityUnavailable
	}
	req.Header.Set("Authorization", "Bearer "+bearer)
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := a.client.Do(req)
	if err != nil {
		return errIdentityUnavailable
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusTooManyRequests || resp.StatusCode >= 500 {
		return errIdentityUnavailable
	}
	if resp.StatusCode != http.StatusOK {
		return errors.New("identity verification rejected")
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, (1<<20)+1))
	if err != nil || len(raw) > 1<<20 || json.Unmarshal(raw, target) != nil {
		return errIdentityUnavailable
	}
	return nil
}

func (a *identityAuthority) authenticate(ctx context.Context, bearer string) (identity, error) {
	parts := strings.Split(bearer, ".")
	if len(parts) != 3 {
		return identity{}, errors.New("invalid bearer")
	}
	raw, err := base64.RawURLEncoding.DecodeString(parts[1])
	var claims struct {
		Iss string `json:"iss"`
		Sub string `json:"sub"`
		Aud string `json:"aud"`
		Exp int64  `json:"exp"`
	}
	if err != nil || json.Unmarshal(raw, &claims) != nil || claims.Iss != pgIdentityIssuer || claims.Aud != "authenticated" || claims.Sub == "" || claims.Exp <= time.Now().Unix() {
		return identity{}, errors.New("invalid bearer claims")
	}
	// Parsed claims never authorize. GoTrue validates the bearer, then the
	// identity RPC resolves current account-wide organization and membership.
	var user struct {
		ID        string `json:"id"`
		Anonymous bool   `json:"is_anonymous"`
	}
	if err := a.read(ctx, http.MethodGet, a.userURL, bearer, &user); err != nil {
		return identity{}, err
	}
	if user.ID != claims.Sub || user.Anonymous {
		return identity{}, errors.New("invalid user")
	}
	var rows []struct {
		Tenant string `json:"tenant_ref"`
		Role   string `json:"tenant_role"`
		Active bool   `json:"is_active"`
	}
	if err := a.read(ctx, http.MethodPost, a.contextsURL, bearer, &rows); err != nil {
		return identity{}, err
	}
	id := identity{Subject: user.ID}
	for _, row := range rows {
		if !row.Active {
			continue
		}
		if id.Tenant != "" || row.Tenant == "" {
			return identity{}, errors.New("ambiguous active organization")
		}
		id.Tenant, id.Role = row.Tenant, row.Role
	}
	if id.Tenant == "" {
		return identity{}, errors.New("active organization required")
	}
	return id, nil
}
