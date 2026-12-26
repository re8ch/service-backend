package main

import (
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"strings"
	"time"
)

var doubaoAuthSQLiteDDL = []string{
	`CREATE TABLE IF NOT EXISTS doubao_login_codes (
 token_hash TEXT PRIMARY KEY, app_id TEXT NOT NULL, open_id TEXT NOT NULL,
 subject TEXT NOT NULL, upstream_token TEXT NOT NULL, scope TEXT NOT NULL,
 expires_at BIGINT NOT NULL, consumed_at BIGINT)`,
	`CREATE TABLE IF NOT EXISTS doubao_mcp_tokens (
 access_hash TEXT PRIMARY KEY, refresh_hash TEXT NOT NULL UNIQUE, app_id TEXT NOT NULL,
 open_id TEXT NOT NULL, subject TEXT NOT NULL, upstream_token TEXT NOT NULL,
 scope TEXT NOT NULL, access_expires_at BIGINT NOT NULL, refresh_expires_at BIGINT NOT NULL,
 revoked_at BIGINT, rotated_at BIGINT, created_at BIGINT NOT NULL, updated_at BIGINT NOT NULL)`,
	`CREATE TABLE IF NOT EXISTS doubao_delete_requests (
 request_id TEXT PRIMARY KEY, open_id TEXT NOT NULL, processed_at BIGINT NOT NULL)`,
}

type doubaoAuth struct {
	db         *runtimeDB
	appID      string
	appSecret  string
	openIDURL  string
	aead       cipher.AEAD
	httpClient *http.Client
}

func configuredDoubaoAuth(db *runtimeDB) (*doubaoAuth, error) {
	appID, secret := strings.TrimSpace(os.Getenv("DOUBAO_APP_ID")), strings.TrimSpace(os.Getenv("DOUBAO_APP_SECRET"))
	keyText := strings.TrimSpace(os.Getenv("DOUBAO_TOKEN_ENCRYPTION_KEY"))
	if appID == "" && secret == "" && keyText == "" {
		return nil, nil
	}
	if appID == "" || secret == "" || keyText == "" {
		return nil, errors.New("incomplete Doubao authentication configuration")
	}
	key, err := base64.StdEncoding.DecodeString(keyText)
	if err != nil || len(key) != 32 {
		return nil, errors.New("DOUBAO_TOKEN_ENCRYPTION_KEY must be base64-encoded 32 bytes")
	}
	block, err := aes.NewCipher(key)
	if err != nil {
		return nil, err
	}
	aead, err := cipher.NewGCM(block)
	if err != nil {
		return nil, err
	}
	// Production PostgreSQL schema is owned by the reviewed tenant_runtime
	// migration. SQLite keeps a local bootstrap exclusively for hermetic tests.
	if !db.postgres() {
		for _, statement := range doubaoAuthSQLiteDDL {
			if _, err = db.Exec(statement); err != nil {
				return nil, err
			}
		}
	}
	url := strings.TrimSpace(os.Getenv("DOUBAO_GET_OPENID_URL"))
	if url == "" {
		url = "https://api.doubao-dev.com/api/login/v1/developer/get_openid"
	}
	if !strings.HasPrefix(url, "https://") {
		return nil, errors.New("Doubao OpenID endpoint requires HTTPS")
	}
	return &doubaoAuth{db: db, appID: appID, appSecret: secret, openIDURL: url, aead: aead, httpClient: &http.Client{Timeout: 8 * time.Second}}, nil
}

func randomDoubaoToken() (string, error) {
	raw := make([]byte, 32)
	if _, err := rand.Read(raw); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(raw), nil
}
func doubaoTokenHash(value string) string {
	sum := sha256.Sum256([]byte(value))
	return hex.EncodeToString(sum[:])
}
func (a *doubaoAuth) seal(value string) (string, error) {
	nonce := make([]byte, a.aead.NonceSize())
	if _, err := rand.Read(nonce); err != nil {
		return "", err
	}
	return base64.RawURLEncoding.EncodeToString(a.aead.Seal(nonce, nonce, []byte(value), nil)), nil
}
func (a *doubaoAuth) open(value string) (string, error) {
	raw, err := base64.RawURLEncoding.DecodeString(value)
	if err != nil || len(raw) < a.aead.NonceSize() {
		return "", errors.New("invalid encrypted token")
	}
	plain, err := a.aead.Open(nil, raw[:a.aead.NonceSize()], raw[a.aead.NonceSize():], nil)
	return string(plain), err
}

func doubaoJSON(w http.ResponseWriter, value any) {
	w.Header().Set("Cache-Control", "no-store")
	writeJSON(w, http.StatusOK, value)
}
func doubaoFailure(w http.ResponseWriter, code int, msg string) {
	doubaoJSON(w, map[string]any{"code": code, "msg": msg, "data": nil})
}

func (a *doubaoAuth) exchangeOpenID(ctx context.Context, loginCode string) (string, error) {
	body, _ := json.Marshal(map[string]string{"app_id": a.appID, "app_secret": a.appSecret, "grant_type": "authorization_code", "login_code": loginCode})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, a.openIDURL, strings.NewReader(string(body)))
	if err != nil {
		return "", err
	}
	req.Header.Set("Content-Type", "application/json")
	resp, err := a.httpClient.Do(req)
	if err != nil {
		return "", err
	}
	defer resp.Body.Close()
	var result struct {
		Code int `json:"code"`
		Data struct {
			OpenID string `json:"open_id"`
		} `json:"data"`
	}
	if resp.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(resp.Body, 65536)).Decode(&result) != nil || result.Code != 0 || result.Data.OpenID == "" {
		return "", errors.New("Doubao login code rejected")
	}
	return result.Data.OpenID, nil
}

func (s *server) doubaoLogin(w http.ResponseWriter, r *http.Request) {
	if s.doubao == nil {
		doubaoFailure(w, 50300, "Doubao authentication is unavailable")
		return
	}
	var in struct {
		AppID       string `json:"app_id"`
		LoginCode   string `json:"login_code"`
		PairingCode string `json:"pairing_code"`
	}
	if json.NewDecoder(http.MaxBytesReader(w, r.Body, 16384)).Decode(&in) != nil || in.AppID != s.doubao.appID || in.LoginCode == "" {
		doubaoFailure(w, 40001, "invalid request")
		return
	}
	bearer, hasBearer := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	var pairedSubject string
	if in.PairingCode != "" {
		if r.Header.Get("Authorization") != "" {
			doubaoFailure(w, 40001, "ambiguous credentials")
			return
		}
		var err error
		bearer, pairedSubject, err = s.doubao.consumePairing(r.Context(), in.PairingCode)
		if err != nil {
			doubaoFailure(w, 40004, "pairing code invalid or expired")
			return
		}
	} else if !hasBearer {
		bearer = ""
	}
	if bearer == "" {
		doubaoFailure(w, 40101, "Re8ch login required")
		return
	}
	id, err := s.verifySupabase(r.Context(), bearer)
	if err != nil || (in.PairingCode != "" && pairedSubject != id.Subject) {
		doubaoFailure(w, 40101, "Re8ch login required")
		return
	}
	openID, err := s.doubao.exchangeOpenID(r.Context(), in.LoginCode)
	if err != nil {
		doubaoFailure(w, 40004, "login_code is invalid or expired")
		return
	}
	code, err := randomDoubaoToken()
	if err != nil {
		doubaoFailure(w, 50000, "token issuance failed")
		return
	}
	sealed, err := s.doubao.seal(bearer)
	if err != nil {
		doubaoFailure(w, 50000, "token issuance failed")
		return
	}
	now := time.Now().Unix()
	_, err = s.doubao.db.Exec(`INSERT INTO doubao_login_codes(token_hash,app_id,open_id,subject,upstream_token,scope,expires_at) VALUES(?,?,?,?,?,?,?)`, doubaoTokenHash(code), in.AppID, openID, id.Subject, sealed, "tenant", now+300)
	if err != nil {
		doubaoFailure(w, 50000, "token issuance failed")
		return
	}
	doubaoJSON(w, map[string]any{"code": code})
}

func (s *server) doubaoFetchToken(w http.ResponseWriter, r *http.Request) {
	if s.doubao == nil {
		doubaoFailure(w, 50300, "Doubao authentication is unavailable")
		return
	}
	var in struct {
		AppID string `json:"app_id"`
		Code  string `json:"code"`
	}
	if json.NewDecoder(http.MaxBytesReader(w, r.Body, 16384)).Decode(&in) != nil || in.AppID != s.doubao.appID || in.Code == "" {
		doubaoFailure(w, 40001, "invalid request")
		return
	}
	tx, err := s.doubao.db.BeginTx(r.Context(), nil)
	if err != nil {
		doubaoFailure(w, 50000, "token issuance failed")
		return
	}
	defer tx.Rollback()
	var openID, subject, upstream, scope string
	var expires int64
	var consumed *int64
	err = tx.QueryRow(`SELECT open_id,subject,upstream_token,scope,expires_at,consumed_at FROM doubao_login_codes WHERE token_hash=? AND app_id=? AND scope='tenant'`, doubaoTokenHash(in.Code), in.AppID).Scan(&openID, &subject, &upstream, &scope, &expires, &consumed)
	now := time.Now().Unix()
	if err != nil || consumed != nil || expires <= now {
		doubaoFailure(w, 40004, "code is invalid, expired, or already used")
		return
	}
	access, e1 := randomDoubaoToken()
	refresh, e2 := randomDoubaoToken()
	if e1 != nil || e2 != nil {
		doubaoFailure(w, 50000, "token issuance failed")
		return
	}
	res, err := tx.Exec(`UPDATE doubao_login_codes SET consumed_at=? WHERE token_hash=? AND consumed_at IS NULL`, now, doubaoTokenHash(in.Code))
	if err != nil {
		doubaoFailure(w, 50000, "token issuance failed")
		return
	}
	affected, _ := res.RowsAffected()
	if affected != 1 {
		doubaoFailure(w, 40004, "code is invalid, expired, or already used")
		return
	}
	_, err = tx.Exec(`INSERT INTO doubao_mcp_tokens(access_hash,refresh_hash,app_id,open_id,subject,upstream_token,scope,access_expires_at,refresh_expires_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)`, doubaoTokenHash(access), doubaoTokenHash(refresh), in.AppID, openID, subject, upstream, scope, now+7200, now+2592000, now, now)
	if err != nil || tx.Commit() != nil {
		doubaoFailure(w, 50000, "token issuance failed")
		return
	}
	doubaoJSON(w, map[string]any{"code": 0, "msg": "success", "data": map[string]any{"access_token": access, "expires_in": 7200, "refresh_token": refresh, "refresh_token_expires_in": 2592000}})
}

func (s *server) doubaoRefreshToken(w http.ResponseWriter, r *http.Request) {
	if s.doubao == nil {
		doubaoFailure(w, 50300, "Doubao authentication is unavailable")
		return
	}
	var in struct {
		AppID   string `json:"app_id"`
		Refresh string `json:"refresh_token"`
	}
	if json.NewDecoder(http.MaxBytesReader(w, r.Body, 16384)).Decode(&in) != nil || in.AppID != s.doubao.appID || in.Refresh == "" {
		doubaoFailure(w, 40001, "invalid request")
		return
	}
	tx, err := s.doubao.db.BeginTx(r.Context(), nil)
	if err != nil {
		doubaoFailure(w, 50000, "token refresh failed")
		return
	}
	defer tx.Rollback()
	var openID, subject, upstream, scope string
	var refreshExpiry int64
	var revoked, rotated *int64
	err = tx.QueryRow(`SELECT open_id,subject,upstream_token,scope,refresh_expires_at,revoked_at,rotated_at FROM doubao_mcp_tokens WHERE refresh_hash=? AND app_id=?`, doubaoTokenHash(in.Refresh), in.AppID).Scan(&openID, &subject, &upstream, &scope, &refreshExpiry, &revoked, &rotated)
	now := time.Now().Unix()
	if err != nil || refreshExpiry <= now || revoked != nil || rotated != nil {
		doubaoFailure(w, 40004, "refresh_token is invalid or expired")
		return
	}
	bearer, err := s.doubao.open(upstream)
	if err != nil {
		doubaoFailure(w, 40004, "refresh_token is invalid or expired")
		return
	}
	verified, err := s.verifySupabase(r.Context(), bearer)
	if err != nil || verified.Subject != subject {
		doubaoFailure(w, 40004, "Re8ch session expired; login is required")
		return
	}
	access, e1 := randomDoubaoToken()
	refresh, e2 := randomDoubaoToken()
	if e1 != nil || e2 != nil {
		doubaoFailure(w, 50000, "token refresh failed")
		return
	}
	res, err := tx.Exec(`UPDATE doubao_mcp_tokens SET rotated_at=?,updated_at=? WHERE refresh_hash=? AND rotated_at IS NULL AND revoked_at IS NULL`, now, now, doubaoTokenHash(in.Refresh))
	if err != nil {
		doubaoFailure(w, 50000, "token refresh failed")
		return
	}
	affected, _ := res.RowsAffected()
	if affected != 1 {
		doubaoFailure(w, 40004, "refresh_token is invalid or expired")
		return
	}
	_, err = tx.Exec(`INSERT INTO doubao_mcp_tokens(access_hash,refresh_hash,app_id,open_id,subject,upstream_token,scope,access_expires_at,refresh_expires_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)`, doubaoTokenHash(access), doubaoTokenHash(refresh), in.AppID, openID, subject, upstream, scope, now+7200, now+2592000, now, now)
	if err != nil || tx.Commit() != nil {
		doubaoFailure(w, 50000, "token refresh failed")
		return
	}
	doubaoJSON(w, map[string]any{"code": 0, "msg": "success", "data": map[string]any{"access_token": access, "expires_in": 7200, "refresh_token": refresh, "refresh_token_expires_in": 2592000}})
}

func (s *server) doubaoDeleteUserInfo(w http.ResponseWriter, r *http.Request) {
	if s.doubao == nil {
		writeJSON(w, 503, map[string]any{"success": false, "error_code": 50300, "error_message": "Doubao authentication is unavailable"})
		return
	}
	var in struct {
		RequestID string `json:"request_id"`
		OpenID    string `json:"open_id"`
		Fields    []struct {
			Name       string `json:"field_name"`
			HardDelete bool   `json:"hard_delete"`
		} `json:"fields"`
	}
	if json.NewDecoder(http.MaxBytesReader(w, r.Body, 32768)).Decode(&in) != nil || in.RequestID == "" || in.OpenID == "" {
		writeJSON(w, 400, map[string]any{"success": false, "error_code": 40001, "error_message": "invalid request"})
		return
	}
	tx, err := s.doubao.db.BeginTx(r.Context(), nil)
	if err != nil {
		writeJSON(w, 500, map[string]any{"success": false, "error_code": 50000, "error_message": "delete failed"})
		return
	}
	defer tx.Rollback()
	now := time.Now().Unix()
	if _, err = tx.Exec(`INSERT INTO doubao_delete_requests(request_id,open_id,processed_at) VALUES(?,?,?) ON CONFLICT(request_id) DO NOTHING`, in.RequestID, in.OpenID, now); err != nil {
		writeJSON(w, 500, map[string]any{"success": false, "error_code": 50000, "error_message": "delete failed"})
		return
	}
	// No Doubao profile fields are stored today. The notification intentionally does not revoke tokens or unlink Re8ch accounts.
	if err = tx.Commit(); err != nil {
		writeJSON(w, 500, map[string]any{"success": false, "error_code": 50000, "error_message": "delete failed"})
		return
	}
	doubaoJSON(w, map[string]any{"success": true, "error_code": 0, "error_message": ""})
}

func (s *server) authenticateDoubaoMCP(r *http.Request) (identity, error) {
	if s.doubao == nil {
		return identity{}, errors.New("Doubao authentication unavailable")
	}
	openID, access := r.Header.Get("X-DB-OPENID"), r.Header.Get("X-DB-ACCESS-TOKEN")
	if openID == "" || access == "" {
		return identity{}, errInvalidToken
	}
	var storedOpenID, subject, upstream string
	var expires int64
	var revoked, rotated *int64
	err := s.doubao.db.QueryRowContext(r.Context(), `SELECT open_id,subject,upstream_token,access_expires_at,revoked_at,rotated_at FROM doubao_mcp_tokens WHERE access_hash=? AND app_id=?`, doubaoTokenHash(access), s.doubao.appID).Scan(&storedOpenID, &subject, &upstream, &expires, &revoked, &rotated)
	if err != nil || storedOpenID != openID || expires <= time.Now().Unix() || revoked != nil || rotated != nil {
		return identity{}, errInvalidToken
	}
	bearer, err := s.doubao.open(upstream)
	if err != nil {
		return identity{}, errInvalidToken
	}
	id, err := s.authenticate(r.Context(), bearer, r.Header.Get("X-RE8CH-Tenant"))
	if err != nil || id.Subject != subject {
		return identity{}, errInvalidToken
	}
	return id, nil
}
