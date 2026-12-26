package main

import (
	"context"
	"encoding/binary"
	"encoding/json"
	"io"
	"net/http"
	"strings"
	"testing"
	"time"
)

func TestRenewalPrivateTransportReplacementAndRollbackOrder(t *testing.T) {
	for _, action := range []string{"reseal", "renew-complete", "renew-rollback"} {
		t.Run(action, func(t *testing.T) {
			oldHTTP := agentCustodyHTTP
			t.Cleanup(func() { agentCustodyHTTP = oldHTTP })
			now := time.Now().UTC()
			target := agentCustodyTarget{UID: "runtime", UserID: "owner", Tenant: "re8ch", SandboxID: "cube"}
			receipt := agentCustodyReceipt{Ref: "credential://agent-session/runtime", PlanHash: strings.Repeat("b", 64), Expires: now.Add(time.Hour), PreviousPlanHash: strings.Repeat("a", 64), PreviousExpiresAt: now.Add(time.Minute)}
			oldFile := agentCustodyFile{Session: agentCustodySession{Access: "old-private", Refresh: "old-refresh"}, Expires: receipt.PreviousExpiresAt, Ref: receipt.Ref, UID: target.UID, Tenant: target.Tenant, User: target.UserID}
			newFile := oldFile
			newFile.Session = agentCustodySession{Access: "new-private", Refresh: "new-refresh"}
			newFile.Expires = receipt.Expires
			newFile.PlanHash = receipt.PlanHash
			events := []string{}
			agentCustodyHTTP = &http.Client{Transport: custodyRoundTrip(func(r *http.Request) (*http.Response, error) {
				if r.URL.Host == "db-rw.re8ch.com" {
					events = append(events, "logout-"+strings.TrimSuffix(strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "), "-private"))
					return custodyResponse(204, ""), nil
				}
				if strings.HasSuffix(r.URL.Path, "process.Process/Start") {
					raw, _ := io.ReadAll(r.Body)
					script := string(raw[5:])
					switch {
					case strings.Contains(script, "ln /root/.re8ch/session.json"):
						events = append(events, "atomic-replace")
					case strings.Contains(script, "mv -T /root/.re8ch/session.previous"):
						events = append(events, "restore-old")
					default:
						events = append(events, "preflight")
					}
					end := []byte(`{"event":{"end":{"exitCode":0}}}`)
					frame := make([]byte, 5+len(end))
					binary.BigEndian.PutUint32(frame[1:5], uint32(len(end)))
					copy(frame[5:], end)
					return custodyResponse(200, string(frame)), nil
				}
				if r.Method == http.MethodGet {
					path := r.URL.Query().Get("path")
					if strings.HasSuffix(path, "session.pending") {
						return custodyResponse(404, ""), nil
					}
					saved := oldFile
					if action == "renew-rollback" && strings.HasSuffix(path, "session.json") {
						saved = newFile
					}
					raw, _ := json.Marshal(saved)
					return custodyResponse(200, string(raw)), nil
				}
				if strings.Contains(r.Header.Get("Content-Type"), "multipart/") {
					events = append(events, "upload-private")
					raw, _ := io.ReadAll(r.Body)
					if !strings.Contains(string(raw), "new-private") {
						t.Fatal("missing private body")
					}
					return custodyResponse(200, "{}"), nil
				}
				if strings.HasSuffix(r.URL.Path, "/Remove") {
					events = append(events, "remove")
					return custodyResponse(200, "{}"), nil
				}
				t.Fatal("unexpected private route")
				return nil, nil
			})}
			if e := cubeRenewSink(context.Background(), action, target, receipt, &newFile.Session); e != nil {
				t.Fatal(e)
			}
			joined := strings.Join(events, ",")
			switch action {
			case "reseal":
				if strings.Contains(joined, "logout") || !strings.HasSuffix(joined, "upload-private,atomic-replace") {
					t.Fatal(events)
				}
			case "renew-complete":
				if !strings.HasSuffix(joined, "logout-old,remove") {
					t.Fatal(events)
				}
			case "renew-rollback":
				if !strings.HasSuffix(joined, "restore-old,logout-new") {
					t.Fatal(events)
				}
			}
		})
	}
}
func TestRenewalPrivateReadRejectsWrongOwnerExpiryAndNewPlan(t *testing.T) {
	oldHTTP := agentCustodyHTTP
	t.Cleanup(func() { agentCustodyHTTP = oldHTTP })
	r := agentCustodyReceipt{Ref: "credential://agent-session/u", PlanHash: strings.Repeat("a", 64), Expires: time.Now().Add(time.Hour)}
	target := agentCustodyTarget{UID: "u", UserID: "owner", Tenant: "re8ch"}
	file := agentCustodyFile{Session: agentCustodySession{Access: "private", Refresh: "refresh"}, Expires: r.Expires, Ref: r.Ref, UID: target.UID, User: "other", Tenant: target.Tenant, PlanHash: r.PlanHash}
	raw, _ := json.Marshal(file)
	agentCustodyHTTP = &http.Client{Transport: custodyRoundTrip(func(*http.Request) (*http.Response, error) { return custodyResponse(200, string(raw)), nil })}
	if _, e := cubeRenewRead(context.Background(), "/sandbox/cube/49983", agentCustodyPrivatePath, target, r, false); e == nil {
		t.Fatal("cross-owner private file accepted")
	}
}
