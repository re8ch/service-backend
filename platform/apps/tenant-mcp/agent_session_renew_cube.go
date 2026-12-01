package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"mime/multipart"
	"net/url"
	"time"
)

type agentRenewalRestoredError struct{}

func (agentRenewalRestoredError) Error() string {
	return "prior custody restored; private cleanup requires recovery"
}

const agentRenewPrivateGuard = "set -eu; test ! -L /root/.re8ch; install -d -m 700 /root/.re8ch; for f in session.json session.pending session.previous; do test ! -L /root/.re8ch/$f; if test -e /root/.re8ch/$f; then test $(stat -c %u /root/.re8ch/$f) = 0; if test \"$f\" = session.pending; then chmod 600 /root/.re8ch/$f; fi; test $(stat -c %a /root/.re8ch/$f) = 600; fi; done"

const agentCustodyBackupPath = "/root/.re8ch/session.previous"

type agentCustodyFile struct {
	Session  agentCustodySession `json:"session"`
	Expires  time.Time           `json:"expiresAt"`
	Ref      string              `json:"custodyRef"`
	UID      string              `json:"runtimeUID"`
	Tenant   string              `json:"organizationRef"`
	User     string              `json:"userId"`
	PlanHash string              `json:"planHash,omitempty"`
}

func cubeRenewRead(ctx context.Context, base, path string, t agentCustodyTarget, r agentCustodyReceipt, old bool) (*agentCustodyFile, error) {
	raw, err := cubeCustodyRequest(ctx, "GET", base+"/files?path="+url.QueryEscape(path), nil, "")
	if errors.Is(err, agentCustodyHTTPStatus(404)) {
		return nil, nil
	}
	if err != nil {
		return nil, err
	}
	var f agentCustodyFile
	expiry, hash := r.Expires, r.PlanHash
	if old {
		expiry, hash = r.PreviousExpiresAt, r.PreviousPlanHash
	}
	if json.Unmarshal(raw, &f) != nil || f.Ref != r.Ref || f.UID != t.UID || f.User != t.UserID || f.Tenant != t.Tenant || !f.Expires.Equal(expiry) || f.Session.Access == "" || f.Session.Refresh == "" || (f.PlanHash != "" && f.PlanHash != hash) || (!old && f.PlanHash != hash) {
		return nil, errors.New("renewal private custody mismatch")
	}
	return &f, nil
}
func cubeRenewRemove(ctx context.Context, base, path string) error {
	raw, _ := json.Marshal(map[string]string{"path": path})
	_, e := cubeCustodyRequest(ctx, "POST", base+"/filesystem.Filesystem/Remove", raw, "application/json")
	if errors.Is(e, agentCustodyHTTPStatus(404)) {
		return nil
	}
	return e
}
func cubeRenewSink(ctx context.Context, action string, t agentCustodyTarget, r agentCustodyReceipt, session *agentCustodySession) error {
	base := "/sandbox/" + url.PathEscape(t.SandboxID) + "/49983"
	if err := cubeCustodyCommand(ctx, base, agentRenewPrivateGuard); err != nil {
		return err
	}
	switch action {
	case "reseal":
		if session == nil {
			return errors.New("renewal session unavailable")
		}
		old, e := cubeRenewRead(ctx, base, agentCustodyPrivatePath, t, r, true)
		if e != nil {
			return e
		}
		if old == nil && r.PreviousExpiresAt.After(time.Now()) {
			return errors.New("unexpired prior custody unavailable")
		}
		if e = cubeCustodyCommand(ctx, base, "set -eu; test ! -L /root/.re8ch; install -d -m 700 /root/.re8ch; test ! -L /root/.re8ch/session.json; test ! -e /root/.re8ch/session.pending; test ! -L /root/.re8ch/session.pending; test ! -e /root/.re8ch/session.previous; test ! -L /root/.re8ch/session.previous"); e != nil {
			return e
		}
		raw, _ := json.Marshal(agentCustodyFile{Session: *session, Expires: r.Expires, Ref: r.Ref, UID: t.UID, Tenant: t.Tenant, User: t.UserID, PlanHash: r.PlanHash})
		var b bytes.Buffer
		w := multipart.NewWriter(&b)
		part, e := w.CreateFormFile("file", "/root/.re8ch/session.pending")
		if e != nil {
			return e
		}
		_, _ = part.Write(raw)
		_ = w.Close()
		if _, e = cubeCustodyRequest(ctx, "POST", base+"/files?path="+url.QueryEscape("/root/.re8ch/session.pending"), b.Bytes(), w.FormDataContentType()); e != nil {
			return e
		}
		// Keep the old inode until the new metadata CAS is durable.
		return cubeCustodyCommand(ctx, base, "set -eu; chmod 600 /root/.re8ch/session.pending; if test -e /root/.re8ch/session.json; then test ! -L /root/.re8ch/session.json; ln /root/.re8ch/session.json /root/.re8ch/session.previous; fi; mv -T /root/.re8ch/session.pending /root/.re8ch/session.json; test $(stat -c %a /root/.re8ch/session.json) = 600; test $(stat -c %u /root/.re8ch/session.json) = 0")
	case "renew-complete":
		old, e := cubeRenewRead(ctx, base, agentCustodyBackupPath, t, r, true)
		if e != nil {
			return e
		}
		if old == nil {
			return nil
		}
		if e = cubeCustodyLogout(ctx, t, old.Session); e != nil {
			return e
		}
		return cubeRenewRemove(ctx, base, agentCustodyBackupPath)
	case "renew-rollback":
		backup, e := cubeRenewRead(ctx, base, agentCustodyBackupPath, t, r, true)
		if e != nil {
			return e
		}
		raw, e := cubeCustodyRequest(ctx, "GET", base+"/files?path="+url.QueryEscape(agentCustodyPrivatePath), nil, "")
		if e != nil && !errors.Is(e, agentCustodyHTTPStatus(404)) {
			return e
		}
		restore := backup != nil
		var revokeNew *agentCustodyFile
		if e == nil {
			var f agentCustodyFile
			if json.Unmarshal(raw, &f) != nil {
				return errors.New("renewal private custody mismatch")
			}
			if f.PlanHash == r.PlanHash {
				f, e := cubeRenewRead(ctx, base, agentCustodyPrivatePath, t, r, false)
				if e != nil {
					return e
				}
				revokeNew = f
				if !restore {
					if e = cubeRenewRemove(ctx, base, agentCustodyPrivatePath); e != nil {
						return e
					}
				}
			} else {
				if _, e = cubeRenewRead(ctx, base, agentCustodyPrivatePath, t, r, true); e != nil {
					return e
				}
				restore = false
				if backup != nil {
					if e = cubeRenewRemove(ctx, base, agentCustodyBackupPath); e != nil {
						return agentRenewalRestoredError{}
					}
				}
			}
		}
		if restore {
			if e = cubeCustodyCommand(ctx, base, "set -eu; test ! -L /root/.re8ch/session.previous; mv -T /root/.re8ch/session.previous /root/.re8ch/session.json"); e != nil {
				return e
			}
		}
		if revokeNew != nil {
			if e = cubeCustodyLogout(ctx, t, revokeNew.Session); e != nil {
				return agentRenewalRestoredError{}
			}
		}
		pending, e := cubeRenewRead(ctx, base, "/root/.re8ch/session.pending", t, r, false)
		if e != nil {
			return agentRenewalRestoredError{}
		}
		if pending != nil {
			if e = cubeCustodyLogout(ctx, t, pending.Session); e != nil {
				return agentRenewalRestoredError{}
			}
			if e = cubeRenewRemove(ctx, base, "/root/.re8ch/session.pending"); e != nil {
				return agentRenewalRestoredError{}
			}
			return nil
		}
		return nil
	}
	return errors.New("unsupported renewal sink action")
}
