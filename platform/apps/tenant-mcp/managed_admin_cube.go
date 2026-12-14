package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"io"
	"mime/multipart"
	"net/http"
	"net/url"
	"strconv"
	"time"
)

type managedCubeFile struct {
	agentCustodyFile
	Scope      *managedCustodyFence `json:"managedScope,omitempty"`
	Generation string               `json:"managedRuntimeGeneration,omitempty"`
}

var managedCubeRejected = errors.New("managed private custody rejected; recovery required")

const managedCubeLock = "/root/.re8ch/managed-session.lock"

func managedCubeRead(ctx context.Context, base string, t agentCustodyTarget) (managedCubeFile, string, error) {
	var f managedCubeFile
	raw, e := cubeCustodyRequest(ctx, "GET", base+"/files?path="+url.QueryEscape(agentCustodyPrivatePath), nil, "")
	if e != nil {
		return f, "", e
	}
	if json.Unmarshal(raw, &f) != nil || f.UID != t.UID || f.User != t.UserID || f.Tenant != t.Tenant || f.Ref != "credential://agent-session/"+t.UID || f.Session.Access == "" || f.Session.Refresh == "" {
		return f, "", managedCubeRejected
	}
	h := sha256.Sum256(raw)
	return f, hex.EncodeToString(h[:]), nil
}
func managedCubeScope(f managedCubeFile, m managedCustodyMeta, exact bool) bool {
	s := f.Scope
	if s == nil {
		return false
	}
	return s.AuthorizationID == m.AuthorizationID && s.UserID == m.UserID && s.RuntimeUID == m.RuntimeUID && s.ProviderSandboxID == m.ProviderSandboxID && s.CustodyRef == m.CustodyRef && f.Generation == m.RuntimeGeneration && f.PlanHash == m.PlanHash && ((!exact && s.Version <= m.Version) || s.Version == m.Version)
}

// Exact bearer is verified by GoTrue before decoded session_id becomes evidence.
func managedCubeVerify(ctx context.Context, t agentCustodyTarget, s agentCustodySession) (string, time.Time, error) {
	c, e := decodeClaims(s.Access)
	if e != nil || c.Subject != t.UserID || c.SessionID == "" || c.Issuer != "https://db-rw.re8ch.com/auth/v1" || c.Audience != "authenticated" {
		return "", time.Time{}, managedCubeRejected
	}
	req, _ := http.NewRequestWithContext(ctx, "GET", "https://db-rw.re8ch.com/auth/v1/user", nil)
	req.Header.Set("Authorization", "Bearer "+s.Access)
	resp, e := agentCustodyHTTP.Do(req)
	if e != nil {
		return "", time.Time{}, managedCubeRejected
	}
	defer resp.Body.Close()
	var u struct {
		ID string `json:"id"`
	}
	if resp.StatusCode != 200 || json.NewDecoder(io.LimitReader(resp.Body, 16000)).Decode(&u) != nil || u.ID != t.UserID {
		return "", time.Time{}, managedCubeRejected
	}
	exp := time.Unix(c.Expires, 0).UTC()
	if !exp.After(time.Now()) {
		return "", time.Time{}, managedCubeRejected
	}
	return c.SessionID, exp, nil
}
func managedCubeUpload(ctx context.Context, base string, f managedCubeFile, hash string) error {
	raw, e := json.Marshal(f)
	if e != nil {
		return managedCubeRejected
	}
	var body bytes.Buffer
	w := multipart.NewWriter(&body)
	p, e := w.CreateFormFile("file", "/root/.re8ch/session.managed-pending")
	if e != nil {
		return e
	}
	_, _ = p.Write(raw)
	_ = w.Close()
	if _, e = cubeCustodyRequest(ctx, "POST", base+"/files?path="+url.QueryEscape("/root/.re8ch/session.managed-pending"), body.Bytes(), w.FormDataContentType()); e != nil {
		return e
	}
	fence := "test ! -e /root/.re8ch/session.json; test ! -L /root/.re8ch/session.json; "
	if hash != "" {
		fence = "test $(sha256sum /root/.re8ch/session.json | cut -d ' ' -f 1) = " + hash + "; "
	}
	return cubeCustodyCommand(ctx, base, "set -eu; "+fence+"test ! -L /root/.re8ch/session.managed-pending; chmod 600 /root/.re8ch/session.managed-pending; test $(stat -c %u /root/.re8ch/session.managed-pending) = 0; mv -T /root/.re8ch/session.managed-pending /root/.re8ch/session.json; rm "+managedCubeLock+"/owner; rmdir "+managedCubeLock)
}
func managedAdminCube(ctx context.Context, action string, t agentCustodyTarget, m managedCustodyMeta, session *agentCustodySession) (string, time.Time, error) {
	fail := func() (string, time.Time, error) { return "", time.Time{}, managedCubeRejected }
	if t.UID != m.RuntimeUID || t.UserID != m.UserID || t.SandboxID != m.ProviderSandboxID || t.Tenant != "re8ch" || m.OrganizationRef != "re8ch" || m.CustodyRef != "credential://agent-session/"+t.UID || m.Version < 1 || m.AuthorizationID == "" || m.RuntimeGeneration == "" {
		return fail()
	}
	if action != "seal" && action != "refresh" && action != "status" && action != "revoke" && action != "legacy-cleanup" {
		return fail()
	}
	if cubeCustodyControl(ctx, t, action == "revoke" || action == "legacy-cleanup") != nil {
		return fail()
	}
	base := "/sandbox/" + url.PathEscape(t.SandboxID) + "/49983"
	if cubeCustodyCommand(ctx, base, agentRenewPrivateGuard) != nil {
		return fail()
	}

	if action != "status" {
		acquire := "set -eu; test ! -L " + managedCubeLock + "; mkdir -m 700 " + managedCubeLock + "; umask 077; printf '%s' " + managedCubeLockOwner(m) + " > " + managedCubeLock + "/owner; test ! -e /root/.re8ch/session.managed-pending; test ! -L /root/.re8ch/session.managed-pending"
		if cubeCustodyCommand(ctx, base, acquire) != nil {
			if action != "refresh" && action != "revoke" {
				return fail()
			}
			previous, _, re := managedCubeRead(ctx, base, t)
			lease, pe := time.Parse(time.RFC3339Nano, m.LeaseUntil)
			if pe != nil {
				lease, pe = time.Parse(time.RFC3339Nano, m.ExpiresAt)
			}
			if re != nil || pe != nil || !managedCubeScope(previous, m, false) || previous.Scope.Version >= m.Version || !previous.Expires.Equal(lease) {
				return fail()
			}
			sid, exp, ve := managedCubeVerify(ctx, t, previous.Session)
			if ve != nil || sid != m.SessionID || exp.Before(lease) {
				return fail()
			}
			prior := m
			prior.Version = previous.Scope.Version
			release := "set -eu; test ! -L " + managedCubeLock + "; test ! -L " + managedCubeLock + "/owner; test $(cat " + managedCubeLock + "/owner) = " + managedCubeLockOwner(prior) + "; test ! -e /root/.re8ch/session.managed-pending; test ! -L /root/.re8ch/session.managed-pending; rm " + managedCubeLock + "/owner; rmdir " + managedCubeLock
			if cubeCustodyCommand(ctx, base, release) != nil || cubeCustodyCommand(ctx, base, acquire) != nil {
				return fail()
			}
		}
	}
	// Authorization IDs are never reused. A permanent private tombstone fences
	// delayed seal/refresh work even after its older process obtains the lock.
	if action == "revoke" || action == "seal" || action == "refresh" || action == "status" {
		if cubeCustodyCommand(ctx, base, managedCubeTombScript(action, m)) != nil {
			return fail()
		}
	}
	f, hash, e := managedCubeRead(ctx, base, t)
	if action == "seal" || action == "legacy-cleanup" || action == "revoke" {
		// Never attest cleanup while another known credential inode remains.
		for _, path := range []string{agentCustodyBackupPath, "/root/.re8ch/session.pending"} {
			_, re := cubeCustodyRequest(ctx, "GET", base+"/files?path="+url.QueryEscape(path), nil, "")
			if !errors.Is(re, agentCustodyHTTPStatus(404)) {
				return fail()
			}
		}
		if (action == "legacy-cleanup" || action == "revoke") && errors.Is(e, agentCustodyHTTPStatus(404)) {
			if cubeCustodyCommand(ctx, base, "set -eu; test ! -e /root/.re8ch/session.json; test ! -L /root/.re8ch/session.json; rm "+managedCubeLock+"/owner; rmdir "+managedCubeLock) != nil {
				return fail()
			}
			return "", time.Time{}, nil
		}
	}

	if action == "seal" {
		if !errors.Is(e, agentCustodyHTTPStatus(404)) || session == nil {
			return fail()
		}
		sid, exp, e := managedCubeVerify(ctx, t, *session)
		limit, te := time.Parse(time.RFC3339Nano, m.ExpiresAt)
		if e != nil || te != nil {
			return fail()
		}
		exp = managedCubeEffectiveLease(exp, limit)
		if !exp.After(time.Now()) {
			return fail()
		}
		f = managedCubeFile{agentCustodyFile: agentCustodyFile{Session: *session, Expires: exp, Ref: m.CustodyRef, UID: t.UID, Tenant: t.Tenant, User: t.UserID, PlanHash: m.PlanHash}, Scope: &m.managedCustodyFence, Generation: m.RuntimeGeneration}
		if managedCubeUpload(ctx, base, f, "") != nil {
			return fail()
		}
		return sid, exp, nil
	}
	if e != nil {
		return fail()
	}
	if action == "legacy-cleanup" {
		exp, pe := time.Parse(time.RFC3339Nano, m.PreviousExpiresAt)
		if f.Scope != nil || pe != nil || !f.Expires.Equal(exp) || (f.PlanHash != "" && f.PlanHash != m.PreviousPlanHash) {
			return fail()
		}
	} else if !managedCubeScope(f, m, action == "status") {
		return fail()
	}
	if action == "status" {
		sid, exp, e := managedCubeVerify(ctx, t, f.Session)
		if e != nil || exp.Before(f.Expires) {
			return fail()
		}
		return sid, f.Expires, nil
	}
	if action == "revoke" || action == "legacy-cleanup" {
		if cubeCustodyLogout(ctx, t, f.Session) != nil {
			return fail()
		}
		if cubeCustodyCommand(ctx, base, "set -eu; test $(sha256sum /root/.re8ch/session.json | cut -d ' ' -f 1) = "+hash+"; rm /root/.re8ch/session.json; rm "+managedCubeLock+"/owner; rmdir "+managedCubeLock) != nil {
			return fail()
		}
		return "", time.Time{}, nil
	}
	old, e := decodeClaims(f.Session.Access)
	if e != nil || old.Subject != t.UserID || old.SessionID != m.SessionID || m.SessionID == "" {
		return fail()
	}
	raw, _ := json.Marshal(map[string]string{"refresh_token": f.Session.Refresh})
	req, _ := http.NewRequestWithContext(ctx, "POST", "https://db-rw.re8ch.com/auth/v1/token?grant_type=refresh_token", bytes.NewReader(raw))
	req.Header.Set("Content-Type", "application/json")
	resp, e := agentCustodyHTTP.Do(req)
	if e != nil {
		return fail()
	}
	defer resp.Body.Close()
	var fresh agentCustodySession
	if resp.StatusCode != 200 || json.NewDecoder(io.LimitReader(resp.Body, 48000)).Decode(&fresh) != nil || fresh.Refresh == "" {
		return fail()
	}
	sid, exp, e := managedCubeVerify(ctx, t, fresh)
	ceiling, pe := time.Parse(time.RFC3339Nano, m.RefreshCeiling)
	if e != nil || pe != nil || sid != m.SessionID {
		return fail()
	}
	exp = managedCubeEffectiveLease(exp, ceiling)
	if !exp.After(time.Now()) {
		return fail()
	}
	f.Session = fresh
	f.Expires = exp
	f.Scope = &m.managedCustodyFence
	if managedCubeUpload(ctx, base, f, hash) != nil {
		return fail()
	}
	return sid, exp, nil
}

func managedCubeTombScript(action string, m managedCustodyMeta) string {
	authHash := sha256.Sum256([]byte(m.AuthorizationID))
	tomb := "/root/.re8ch/managed-revoked-" + hex.EncodeToString(authHash[:])
	if action == "revoke" {
		return "set -eu; test ! -L " + tomb + "; umask 077; printf '%s' " + strconv.FormatInt(m.Version, 10) + " > " + tomb
	}
	return "set -eu; test ! -e " + tomb + "; test ! -L " + tomb
}

func managedCubeLockOwner(m managedCustodyMeta) string {
	h := sha256.Sum256([]byte(m.AuthorizationID))
	return hex.EncodeToString(h[:]) + ":" + strconv.FormatInt(m.Version, 10)
}

func managedCubeEffectiveLease(actual, limit time.Time) time.Time {
	if limit.Before(actual) {
		actual = limit
	}
	return actual.UTC().Truncate(time.Second)
}
