package main

import (
	"context"
	"crypto/subtle"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

const githubSourceCleanupAudience = "re8ch-source-cleanup"
const githubSourceCleanupClient = "system:serviceaccount:tenant-infrastructure:harbor-supply-chain"

var githubSourceCleanupKubeClient = kubeClient

func githubSourceCleanupAuthenticated(r *http.Request, username string) (bool, error) {
	header := r.Header.Get("Authorization")
	if username != githubSourceCleanupClient || !strings.HasPrefix(header, "Bearer ") || len(header) <= len("Bearer ") || len(header) > 16391 {
		return false, nil
	}
	client, base, serviceToken, err := githubSourceCleanupKubeClient()
	if err != nil {
		return false, err
	}
	ctx, cancel := context.WithTimeout(r.Context(), 3*time.Second)
	defer cancel()
	payload, _ := json.Marshal(map[string]any{"apiVersion": "authentication.k8s.io/v1", "kind": "TokenReview", "spec": map[string]any{"token": strings.TrimPrefix(header, "Bearer "), "audiences": []string{githubSourceCleanupAudience}}})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, base+"/apis/authentication.k8s.io/v1/tokenreviews", strings.NewReader(string(payload)))
	if err != nil {
		return false, err
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Authorization", "Bearer "+serviceToken)
	response, err := client.Do(req)
	if err != nil {
		return false, err
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK && response.StatusCode != http.StatusCreated {
		return false, errors.New("Kubernetes TokenReview failed")
	}
	var result struct {
		Status struct {
			Authenticated bool `json:"authenticated"`
			User          struct {
				Username string `json:"username"`
			} `json:"user"`
			Audiences []string `json:"audiences"`
		} `json:"status"`
	}
	if json.NewDecoder(io.LimitReader(response.Body, 65536)).Decode(&result) != nil {
		return false, errors.New("invalid Kubernetes TokenReview")
	}
	for _, audience := range result.Status.Audiences {
		if audience == githubSourceCleanupAudience && result.Status.Authenticated && result.Status.User.Username == username {
			return true, nil
		}
	}
	return false, nil
}

type githubSourceRevokeHTTPInput struct {
	TenantRef      string `json:"tenantRef"`
	Repository     string `json:"repository"`
	Revision       string `json:"revision"`
	Purpose        string `json:"purpose"`
	CredentialRef  string `json:"credentialRef"`
	IdempotencyKey string `json:"idempotencyKey"`
}

func githubSourceRevokeServiceAuthenticated(r *http.Request) (bool, bool, error) {
	if username := os.Getenv("SOURCE_CREDENTIAL_REVOKE_CLIENT"); username != "" {
		authorized, err := githubSourceCleanupAuthenticated(r, username)
		return authorized, true, err
	}
	configured := os.Getenv("SOURCE_CREDENTIAL_REVOKE_TOKEN")
	header := r.Header.Get("Authorization")
	if configured == "" {
		return false, false, nil
	}
	if !strings.HasPrefix(header, "Bearer ") || len(header) > 4096 {
		return false, true, nil
	}
	supplied := strings.TrimPrefix(header, "Bearer ")
	return len(supplied) == len(configured) && subtle.ConstantTimeCompare([]byte(supplied), []byte(configured)) == 1, true, nil
}

func decodeGitHubSourceRevokeHTTP(r *http.Request) (githubSourceRevokeHTTPInput, error) {
	var in githubSourceRevokeHTTPInput
	decoder := json.NewDecoder(io.LimitReader(r.Body, 64<<10))
	decoder.DisallowUnknownFields()
	if err := decoder.Decode(&in); err != nil {
		return in, errors.New("invalid source credential revocation request")
	}
	var extra any
	if decoder.Decode(&extra) != io.EOF {
		return in, errors.New("invalid source credential revocation request")
	}
	return in, nil
}

func (s *server) githubSourceRevokeHTTP(w http.ResponseWriter, r *http.Request) {
	authorized, configured, authErr := githubSourceRevokeServiceAuthenticated(r)
	if authErr != nil {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "source_credential_revoke_identity_unavailable"})
		return
	}
	if !configured {
		writeJSON(w, http.StatusServiceUnavailable, map[string]string{"error": "source_credential_revoke_unavailable"})
		return
	}
	if !authorized {
		w.Header().Set("WWW-Authenticate", `Bearer realm="re8ch-source-credential-revoke"`)
		writeJSON(w, http.StatusUnauthorized, map[string]string{"error": "invalid_service_credential"})
		return
	}
	in, err := decodeGitHubSourceRevokeHTTP(r)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "invalid_request"})
		return
	}
	credential := githubSourceInput{
		Action: "revoke", Repository: in.Repository, Revision: in.Revision,
		Purpose: in.Purpose, CredentialRef: in.CredentialRef, IdempotencyKey: in.IdempotencyKey,
	}
	_, planHash, err := githubSourcePlan(in.TenantRef, credential)
	if err != nil {
		writeJSON(w, http.StatusBadRequest, map[string]string{"error": "source_binding_mismatch"})
		return
	}
	credential.Apply, credential.PlanHash = true, planHash
	result, err := s.githubSourceCredential(r.Context(), identity{
		Subject: "service://harbor-supply-chain", Tenant: in.TenantRef, Role: "admin", Service: true,
	}, credential)
	if err != nil {
		status, code := http.StatusBadGateway, "source_credential_revoke_failed"
		if strings.Contains(err.Error(), "idempotency_key") {
			status, code = http.StatusConflict, "idempotency_conflict"
		} else if strings.Contains(err.Error(), "mismatch") || strings.Contains(err.Error(), "outside") || strings.Contains(err.Error(), "permissions") {
			status, code = http.StatusBadRequest, "source_binding_mismatch"
		}
		writeJSON(w, status, map[string]string{"error": code})
		return
	}
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, result)
}
