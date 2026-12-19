package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"net/url"
	"strings"
	"time"
)

type agentCustodyHTTPStatus int

func (e agentCustodyHTTPStatus) Error() string { return "private transport rejected" }

const agentCustodyPrivatePath = "/root/.re8ch/session.json"

var agentCustodyHTTP = &http.Client{Timeout: 20 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}

func cubeCustodyRequest(ctx context.Context, method, path string, body []byte, ct string) ([]byte, error) {
	req, _ := http.NewRequestWithContext(ctx, method, "http://cube-recovery-proxy.cube-trial.svc.cluster.local"+path, bytes.NewReader(body))
	req.Header.Set("Content-Type", ct)
	req.Header.Set("Connect-Protocol-Version", "1")
	req.Header.Set("Authorization", "Basic cm9vdDo=")
	response, err := agentCustodyHTTP.Do(req)
	if err != nil {
		return nil, errors.New("private transport unavailable")
	}
	defer response.Body.Close()
	if response.StatusCode < 200 || response.StatusCode >= 300 {
		return nil, agentCustodyHTTPStatus(response.StatusCode)
	}
	return io.ReadAll(io.LimitReader(response.Body, 128000))
}
func cubeCustodyControl(ctx context.Context, t agentCustodyTarget, cleanup bool) error {
	key, err := kubeSecretValue(ctx, "cube-trial", "cube-recovery-secret", "cube-admin-token")
	if err != nil {
		return errors.New("Cube owner unavailable")
	}
	get := func(path string) ([]byte, error) {
		req, _ := http.NewRequestWithContext(ctx, "GET", "http://cube-recovery-api.cube-trial.svc.cluster.local:3000"+path, nil)
		req.Header.Set("X-API-Key", key)
		resp, e := agentCustodyHTTP.Do(req)
		if e != nil {
			return nil, errors.New("Cube unavailable")
		}
		defer resp.Body.Close()
		if resp.StatusCode != 200 {
			return nil, errors.New("Cube rejected")
		}
		return io.ReadAll(io.LimitReader(resp.Body, 2<<20))
	}
	raw, err := get("/sandboxes/" + url.PathEscape(t.SandboxID))
	if err != nil {
		return err
	}
	var v map[string]any
	if json.Unmarshal(raw, &v) != nil || asString(v, "sandboxID") != t.SandboxID {
		return errors.New("Cube runtime unavailable")
	}
	state := asString(v, "state")
	if state != "running" && (!cleanup || state != "paused") {
		return errors.New("Cube runtime unavailable")
	}
	raw, err = get("/v2/sandboxes")
	if err != nil {
		return err
	}
	var items []map[string]any
	if json.Unmarshal(raw, &items) != nil {
		var envelope map[string]json.RawMessage
		if json.Unmarshal(raw, &envelope) != nil {
			return errors.New("Cube ownership unavailable")
		}
		if json.Unmarshal(envelope["sandboxes"], &items) != nil && json.Unmarshal(envelope["items"], &items) != nil {
			return errors.New("Cube ownership unavailable")
		}
	}
	for _, item := range items {
		m := object(item["metadata"])
		if asString(item, "sandboxID") == t.SandboxID && asString(m, "re8ch.instance_uid") == t.UID && asString(m, "re8ch.tenant") == t.Tenant {
			retries, _ := ctx.Value(expiryRetryKey{}).(expiryRetries)
			return retries.resume(t.SandboxID, state, time.Now(), func() error {
				req, _ := http.NewRequestWithContext(ctx, "POST", "http://cube-recovery-api.cube-trial.svc.cluster.local:3000/sandboxes/"+url.PathEscape(t.SandboxID)+"/resume", strings.NewReader("{}"))
				req.Header.Set("X-API-Key", key)
				req.Header.Set("Content-Type", "application/json")
				resp, err := agentCustodyHTTP.Do(req)
				if err != nil {
					return errors.New("Cube cleanup resume unavailable")
				}
				resp.Body.Close()
				if resp.StatusCode < 200 || resp.StatusCode >= 300 {
					return errors.New("Cube cleanup resume rejected")
				}
				raw, err := get("/sandboxes/" + url.PathEscape(t.SandboxID))
				if err != nil {
					return err
				}
				var current map[string]any
				if json.Unmarshal(raw, &current) != nil || asString(current, "sandboxID") != t.SandboxID || asString(current, "state") != "running" {
					return errors.New("Cube cleanup resume unverified")
				}
				return nil
			})
		}
	}
	return errors.New("Cube ownership mismatch")
}
func cubeCustodyCommand(ctx context.Context, base, script string) error {
	raw, _ := json.Marshal(map[string]any{"process": map[string]any{"cmd": "/bin/sh", "args": []string{"-c", script}, "envs": map[string]string{}, "cwd": "/root"}})
	frame := make([]byte, 5+len(raw))
	binary.BigEndian.PutUint32(frame[1:5], uint32(len(raw)))
	copy(frame[5:], raw)
	value, err := cubeCustodyRequest(ctx, "POST", base+"/process.Process/Start", frame, "application/connect+json")
	if err != nil {
		return err
	}
	ended := false
	for len(value) >= 5 {
		flags := value[0]
		n := int(binary.BigEndian.Uint32(value[1:5]))
		value = value[5:]
		if n > len(value) {
			return errors.New("invalid private command response")
		}
		payload := value[:n]
		value = value[n:]
		if flags&2 != 0 {
			continue
		}
		var event struct {
			Event struct {
				End *struct {
					ExitCode      *int   `json:"exitCode"`
					ExitCodeSnake *int   `json:"exit_code"`
					Error         string `json:"error"`
					Exited        bool   `json:"exited"`
					Status        string `json:"status"`
				} `json:"end"`
			} `json:"event"`
		}
		if json.Unmarshal(payload, &event) != nil {
			return errors.New("invalid private command response")
		}
		if event.Event.End != nil {
			end := event.Event.End
			code := end.ExitCode
			if code == nil {
				code = end.ExitCodeSnake
			}
			if end.Error != "" || (code != nil && *code != 0) || (code == nil && (!end.Exited || end.Status != "exit status 0")) {
				return errors.New("private command failed")
			}
			ended = true
		}
	}
	if !ended || len(value) != 0 {
		return errors.New("private command incomplete")
	}
	return nil
}
func cubeAgentCustodySink(ctx context.Context, action string, t agentCustodyTarget, receipt agentCustodyReceipt, session *agentCustodySession) error {
	if err := cubeCustodyControl(ctx, t, action == "revoke"); err != nil {
		return err
	}
	if action == "reseal" || action == "renew-complete" || action == "renew-rollback" {
		return cubeRenewSink(ctx, action, t, receipt, session)
	}
	base := "/sandbox/" + url.PathEscape(t.SandboxID) + "/49983"
	if action == "seal" {
		if err := cubeCustodyCommand(ctx, base, "set -eu; test ! -L /root/.re8ch; install -d -m 700 /root/.re8ch; test ! -L /root/.re8ch/session.pending; test ! -e /root/.re8ch/session.json"); err != nil {
			return err
		}
		encoded, _ := json.Marshal(map[string]any{"session": session, "expiresAt": receipt.Expires, "custodyRef": receipt.Ref, "runtimeUID": t.UID, "organizationRef": t.Tenant, "userId": t.UserID})
		var body bytes.Buffer
		writer := multipart.NewWriter(&body)
		part, err := writer.CreateFormFile("file", "/root/.re8ch/session.pending")
		if err != nil {
			return err
		}
		_, _ = part.Write(encoded)
		_ = writer.Close()
		if _, err = cubeCustodyRequest(ctx, "POST", base+"/files?path="+url.QueryEscape("/root/.re8ch/session.pending"), body.Bytes(), writer.FormDataContentType()); err != nil {
			return err
		}
		return cubeCustodyCommand(ctx, base, "set -eu; chmod 600 /root/.re8ch/session.pending; mv -T /root/.re8ch/session.pending /root/.re8ch/session.json; test $(stat -c %a /root/.re8ch/session.json) = 600; test $(stat -c %u /root/.re8ch/session.json) = 0")
	}
	if action != "revoke" {
		return errors.New("unsupported custody action")
	}
	return cubeCustodyCleanup(ctx, base, t, receipt)
}

func cubeCustodyCleanup(ctx context.Context, base string, t agentCustodyTarget, receipt agentCustodyReceipt) error {
	locked := false
	startedIO := false
	defer func() {
		if locked && !startedIO {
			_ = cubeCustodyCommand(ctx, base, "set -eu; test ! -e "+managedCubeLock+"/owner; test ! -L "+managedCubeLock+"/owner; rmdir "+managedCubeLock)
		}
	}()
	for _, path := range []string{"/root/.re8ch/session.pending", agentCustodyPrivatePath, agentCustodyBackupPath} {
		raw, err := cubeCustodyRequest(ctx, "GET", base+"/files?path="+url.QueryEscape(path), nil, "")
		if errors.Is(err, agentCustodyHTTPStatus(404)) {
			continue
		}
		if err != nil {
			return err
		}
		var saved struct {
			Session      agentCustodySession `json:"session"`
			Ref          string              `json:"custodyRef"`
			UID          string              `json:"runtimeUID"`
			User         string              `json:"userId"`
			Expires      time.Time           `json:"expiresAt"`
			PlanHash     string              `json:"planHash"`
			ManagedScope json.RawMessage     `json:"managedScope"`
		}
		if json.Unmarshal(raw, &saved) != nil || saved.Ref != receipt.Ref || saved.UID != t.UID || saved.User != t.UserID || saved.Session.Access == "" || saved.Session.Refresh == "" || len(saved.ManagedScope) > 0 || !saved.Expires.Equal(receipt.Expires) || saved.PlanHash != receipt.PlanHash {
			return errors.New("private custody mismatch")
		}
		if !locked {
			if err := cubeCustodyCommand(ctx, base, "set -eu; test ! -L "+managedCubeLock+"; mkdir -m 700 "+managedCubeLock); err != nil {
				return err
			}
			locked = true
		}
		digest := fmt.Sprintf("%x", sha256.Sum256(raw))
		if err := cubeCustodyCommand(ctx, base, "set -eu; test ! -L "+path+"; test $(sha256sum "+path+" | cut -d ' ' -f 1) = "+digest); err != nil {
			return err
		}
		startedIO = true
		if err := cubeCustodyLogout(ctx, t, saved.Session); err != nil {
			return err
		}
		err = cubeCustodyCommand(ctx, base, "set -eu; test ! -L "+path+"; test $(sha256sum "+path+" | cut -d ' ' -f 1) = "+digest+"; rm "+path)
		if err != nil && !errors.Is(err, agentCustodyHTTPStatus(404)) {
			return err
		}
	}
	if locked {
		return cubeCustodyCommand(ctx, base, "rmdir "+managedCubeLock)
	}
	return nil
}

func cubeCustodyLogout(ctx context.Context, t agentCustodyTarget, session agentCustodySession) error {
	logout := func(access string) (int, error) {
		req, _ := http.NewRequestWithContext(ctx, "POST", "https://db-rw.re8ch.com/auth/v1/logout?scope=local", strings.NewReader("{}"))
		req.Header.Set("Authorization", "Bearer "+access)
		req.Header.Set("Content-Type", "application/json")
		resp, err := agentCustodyHTTP.Do(req)
		if err != nil {
			return 0, errors.New("session revocation unavailable")
		}
		defer resp.Body.Close()
		return resp.StatusCode, nil
	}
	status, err := logout(session.Access)
	if err != nil {
		return err
	}
	if status == 200 || status == 204 {
		return nil
	}
	if status != 401 && status != 403 {
		return errors.New("session revocation rejected")
	}
	raw, _ := json.Marshal(map[string]string{"refresh_token": session.Refresh})
	req, _ := http.NewRequestWithContext(ctx, "POST", "https://db-rw.re8ch.com/auth/v1/token?grant_type=refresh_token", bytes.NewReader(raw))
	req.Header.Set("Content-Type", "application/json")
	resp, err := agentCustodyHTTP.Do(req)
	if err != nil {
		return errors.New("expired session revocation unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode != 200 {
		var denied struct {
			Code string `json:"error_code"`
		}
		_ = json.NewDecoder(io.LimitReader(resp.Body, 16000)).Decode(&denied)
		if (resp.StatusCode == 400 || resp.StatusCode == 401) && (denied.Code == "refresh_token_not_found" || denied.Code == "refresh_token_already_used" || denied.Code == "session_not_found") {
			return nil
		}
		return errors.New("expired session revocation rejected")
	}
	var fresh agentCustodySession
	if json.NewDecoder(io.LimitReader(resp.Body, 48000)).Decode(&fresh) != nil || fresh.Access == "" {
		return errors.New("invalid refreshed session")
	}
	claims, err := decodeClaims(fresh.Access)
	if err != nil || claims.Subject != t.UserID {
		return errors.New("refreshed session ownership mismatch")
	}
	status, err = logout(fresh.Access)
	if err != nil || status != 200 && status != 204 {
		return errors.New("refreshed session revocation rejected")
	}
	return nil
}
