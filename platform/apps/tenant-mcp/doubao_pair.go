package main

import (
	"context"
	"errors"
	"net/http"
	"strings"
	"time"
)

// Only User Hub may request pairing. Neither the host nor the plugin receives the browser session.
func (s *server) doubaoPair(w http.ResponseWriter, r *http.Request) {
	w.Header().Set("Cache-Control", "no-store")
	w.Header().Set("Vary", "Origin")
	if r.Header.Get("Origin") != "https://auth.re8ch.com" {
		http.Error(w, "forbidden", 403)
		return
	}
	w.Header().Set("Access-Control-Allow-Origin", "https://auth.re8ch.com")
	if r.Method == http.MethodOptions {
		w.Header().Set("Access-Control-Allow-Methods", "POST, OPTIONS")
		w.Header().Set("Access-Control-Allow-Headers", "Authorization")
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if s.doubao == nil {
		doubaoFailure(w, 50300, "Doubao authentication is unavailable")
		return
	}
	bearer, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	if !ok || bearer == "" {
		doubaoFailure(w, 40101, "Re8ch login required")
		return
	}
	id, err := s.verifySupabase(r.Context(), bearer)
	if err != nil || id.Subject == "" {
		doubaoFailure(w, 40101, "Re8ch login required")
		return
	}
	a := s.doubao
	code, err := randomDoubaoToken()
	if err != nil {
		doubaoFailure(w, 50000, "pairing unavailable")
		return
	}
	sealed, err := a.seal(bearer)
	if err != nil {
		doubaoFailure(w, 50000, "pairing unavailable")
		return
	}
	now := time.Now().Unix()
	_, err = a.db.ExecContext(r.Context(), `INSERT INTO doubao_login_codes(token_hash,app_id,open_id,subject,upstream_token,scope,expires_at) VALUES(?,?,'',?,?,'doubao_pair',?)`, doubaoTokenHash("pair:"+code), a.appID, id.Subject, sealed, now+300)
	if err != nil {
		doubaoFailure(w, 50000, "pairing unavailable")
		return
	}
	doubaoJSON(w, map[string]any{"pairing_code": code, "expires_in": 300})
}

func (a *doubaoAuth) consumePairing(ctx context.Context, code string) (string, string, error) {
	if len(code) != 43 {
		return "", "", errors.New("invalid pairing code")
	}
	var sealed, subject string
	// Burn before exchanging the host code, including when the upstream exchange fails.
	err := a.db.QueryRowContext(ctx, `DELETE FROM doubao_login_codes WHERE token_hash=? AND app_id=? AND scope='doubao_pair' AND expires_at>? AND consumed_at IS NULL RETURNING upstream_token,subject`, doubaoTokenHash("pair:"+code), a.appID, time.Now().Unix()).Scan(&sealed, &subject)
	if err != nil {
		return "", "", err
	}
	bearer, err := a.open(sealed)
	return bearer, subject, err
}
