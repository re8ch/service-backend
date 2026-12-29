package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"
)

func TestProviderCredentialAdoptionOwnershipRotationAndRevocation(t *testing.T) {
	s := testServer(t)
	ctx := context.Background()
	owner := identity{Tenant: "re8ch", Subject: "owner"}
	ref := "credential://stalwart/re8ch/0123456789abcdef0123456789abcdef"
	t.Setenv("STALWART_URL", "https://id.re8ch.com")
	t.Setenv("COLLABORATION_CREDENTIAL_NAMESPACE", "stalwart-credentials")
	material := map[string]string{"tenant": "re8ch", "subject": "owner", "origin": "https://id.re8ch.com", "credentialType": "stalwart-app-password-v1", "accountID": "account-1", "providerCredentialID": "credential-1", "username": "aurora", "password": "app_test-only", "expiresAt": time.Now().Add(time.Hour).UTC().Format(time.RFC3339)}
	old := collaborationBrokerRequest
	t.Cleanup(func() { collaborationBrokerRequest = old })
	collaborationBrokerRequest = func(_ context.Context, method, path string, _ any) (map[string]any, error) {
		if method != http.MethodGet || path != "/api/v1/namespaces/credential-broker/secrets/stalwart-app-0123456789abcdef0123456789abcdef" {
			t.Fatalf("unexpected broker request %s %s", method, path)
		}
		data := map[string]any{}
		for key, value := range material {
			data[key] = base64.StdEncoding.EncodeToString([]byte(value))
		}
		return map[string]any{"metadata": map[string]any{"labels": map[string]any{"credentials.re8ch.com/provider": "stalwart", "credentials.re8ch.com/tenant": "re8ch", "credentials.re8ch.com/subject": tokenDigest("owner")[:32], "credentials.re8ch.com/type": "app-password-source"}}, "data": data}, nil
	}
	scopes := []string{"mail.read", "mail.send"}
	plan, err := s.adoptProviderCollaboration(ctx, owner, ref, "workload:aurora", scopes, false, "", "")
	if err != nil {
		t.Fatal(err)
	}
	for _, bad := range []identity{{Tenant: "other", Subject: "owner"}, {Tenant: "re8ch", Subject: "other"}, {Tenant: "re8ch", Subject: "owner", Service: true}} {
		if _, err = s.adoptProviderCollaboration(ctx, bad, ref, "workload:aurora", scopes, false, "", ""); err == nil {
			t.Fatal("accepted mismatched owner")
		}
	}
	if _, err = s.adoptProviderCollaboration(ctx, owner, ref, "workload:aurora", scopes, true, "wrong", "test-adopt-1"); err == nil {
		t.Fatal("accepted stale plan")
	}
	ready, err := s.adoptProviderCollaboration(ctx, owner, ref, "workload:aurora", scopes, true, plan["planHash"].(string), "test-adopt-1")
	if err != nil || ready["state"] != "Ready" {
		t.Fatalf("%v %v", ready, err)
	}
	encoded, _ := json.Marshal(ready)
	if strings.Contains(string(encoded), "app_test-only") || strings.Contains(string(encoded), "credential-1") {
		t.Fatal("provider material leaked")
	}
	retry, err := s.adoptProviderCollaboration(ctx, owner, ref, "workload:aurora", scopes, true, plan["planHash"].(string), "test-adopt-1")
	if err != nil || retry["connectionRef"] != ready["connectionRef"] {
		t.Fatal("adoption is not idempotent")
	}
	material["password"] = "app_rotated-test-only"
	data, _, err := providerCollaborationCredential(ctx, owner, ref)
	if err != nil || data["password"] != "app_rotated-test-only" {
		t.Fatal("rotation was not reread")
	}
	material["expiresAt"] = time.Now().Add(-time.Hour).UTC().Format(time.RFC3339)
	if _, _, err = providerCollaborationCredential(ctx, owner, ref); err == nil {
		t.Fatal("expired source accepted")
	}
}

func TestAdministrativeProviderAdoptionDerivesOwnerAndBindsActor(t *testing.T) {
	s := testServer(t)
	owner := "11111111-1111-1111-1111-111111111111"
	t.Setenv("STALWART_URL", "https://id.re8ch.com")
	t.Setenv("COLLABORATION_CREDENTIAL_NAMESPACE", "stalwart-credentials")
	oldInstance, oldBroker := collaborationInstanceRequest, collaborationBrokerRequest
	t.Cleanup(func() { collaborationInstanceRequest = oldInstance; collaborationBrokerRequest = oldBroker })
	class := "collaboration.stalwart.v1"
	collaborationInstanceRequest = func(_ context.Context, method, path string, _ any) (map[string]any, error) {
		if method != http.MethodGet || !strings.HasSuffix(path, "/tenantserviceinstances/centurion-aurora-mail") {
			t.Fatal("unexpected instance request")
		}
		return map[string]any{"metadata": map[string]any{"uid": "instance-uid", "labels": map[string]any{"tenancy.re8ch.com/tenant": "re8ch"}}, "spec": map[string]any{"serviceClass": class, "lifecycle": "Requested", "tenantRef": "re8ch", "parameters": map[string]any{"identityUserRef": owner}}, "status": map[string]any{"access": map[string]any{"providerCredentialRef": "credential://stalwart/re8ch/0123456789abcdef0123456789abcdef"}}}, nil
	}
	collaborationBrokerRequest = func(_ context.Context, method, path string, _ any) (map[string]any, error) {
		if method != http.MethodGet || path != "/api/v1/namespaces/credential-broker/secrets/stalwart-app-0123456789abcdef0123456789abcdef" {
			t.Fatalf("unexpected provider source request %s %s", method, path)
		}
		data := map[string]any{}
		for key, value := range map[string]string{"tenant": "re8ch", "subject": owner, "origin": "https://id.re8ch.com", "credentialType": "stalwart-app-password-v1", "accountID": "account-1", "providerCredentialID": "credential-1", "username": "aurora", "password": "app_test-only", "expiresAt": time.Now().Add(time.Hour).UTC().Format(time.RFC3339)} {
			data[key] = base64.StdEncoding.EncodeToString([]byte(value))
		}
		return map[string]any{"metadata": map[string]any{"labels": map[string]any{"credentials.re8ch.com/provider": "stalwart", "credentials.re8ch.com/tenant": "re8ch", "credentials.re8ch.com/subject": tokenDigest(owner)[:32], "credentials.re8ch.com/type": "app-password-source"}}, "data": data}, nil
	}
	input := platformCollaborationAdoptionInput{Namespace: "re8ch-default", MailboxInstance: "centurion-aurora-mail", WorkloadSubject: "workload:aurora", Scopes: []string{"mail.read", "mail.send"}}
	admin := identity{Tenant: "admin", Subject: "admin-actor", PlatformAdmin: true}
	ctx := context.WithValue(context.Background(), identityKey{}, admin)
	plan, err := s.adoptPlatformCollaboration(ctx, input)
	if err != nil || plan["mailboxIdentityRef"] != owner {
		t.Fatalf("%v %v", plan, err)
	}
	input.Apply = true
	input.PlanHash = plan["planHash"].(string)
	input.IdempotencyKey = "admin-adoption-test"
	other := context.WithValue(context.Background(), identityKey{}, identity{Tenant: "admin", Subject: "other-admin", PlatformAdmin: true})
	if _, err = s.adoptPlatformCollaboration(other, input); err == nil {
		t.Fatal("administrative plan transferred between actors")
	}
	ready, err := s.adoptPlatformCollaboration(ctx, input)
	if err != nil || ready["state"] != "Ready" {
		t.Fatalf("%v %v", ready, err)
	}
	c, err := s.collaborationConnection(ctx, identity{Tenant: "re8ch", Subject: owner}, ready["connectionRef"].(string))
	if err != nil || c.Subject != owner {
		t.Fatal("administrator replaced mailbox owner")
	}
	t.Run("new key recovers exact binding without rotating it", func(t *testing.T) {
		retry := input
		retry.IdempotencyKey = "different-request-key"
		retry.Scopes = []string{"mail.send", "mail.read"}
		reused, err := s.adoptPlatformCollaboration(ctx, retry)
		if err != nil || reused["connectionRef"] != c.Ref || reused["expiresAt"] != c.Expires {
			t.Fatalf("existing binding not recovered: %v", err)
		}
		var count int
		if err := s.db.QueryRow("SELECT count(*) FROM collaboration_connections").Scan(&count); err != nil || count != 1 {
			t.Fatalf("unexpected row count %d: %v", count, err)
		}
		check, err := s.collaborationConnection(ctx, identity{Tenant: c.Tenant, Subject: c.Subject}, c.Ref)
		if err != nil || check != c {
			t.Fatal("existing binding was changed")
		}
	})
	for name, mutation := range map[string]string{
		"wrong owner":      "subject='unrelated'",
		"wrong account":    "account_id='different'",
		"wrong credential": "provider_credential_ref='different'",
		"broader scopes":   `scopes='["mail.read","mail.send","calendar.read"]'`,
		"narrower scopes":  `scopes='["mail.read"]'`,
		"expired":          "expires=1",
		"stale":            "state='ReauthorizationRequired'",
	} {
		t.Run(name, func(t *testing.T) {
			db := testServer(t)
			if _, err := db.adoptPlatformCollaboration(ctx, input); err != nil {
				t.Fatal(err)
			}
			if _, err := db.db.Exec("UPDATE collaboration_connections SET " + mutation); err != nil {
				t.Fatal(err)
			}
			before, err := db.collaborationConnectionByRef(ctx, c.Ref)
			if err != nil {
				t.Fatal(err)
			}
			for _, key := range []string{input.IdempotencyKey, "different-request-key"} {
				retry := input
				retry.IdempotencyKey = key
				if out, err := db.adoptPlatformCollaboration(ctx, retry); out != nil || err == nil || err.Error() != "collaboration binding conflict" {
					t.Fatalf("expected redacted conflict, got %v", err)
				}
			}
			after, err := db.collaborationConnectionByRef(ctx, c.Ref)
			if err != nil || before != after {
				t.Fatal("conflicting binding was changed")
			}
		})
	}
	t.Run("revoked key cannot select a different active row", func(t *testing.T) {
		db := testServer(t)
		if _, err := db.adoptPlatformCollaboration(ctx, input); err != nil {
			t.Fatal(err)
		}
		if _, err := db.db.Exec("UPDATE collaboration_connections SET state='Revoked'"); err != nil {
			t.Fatal(err)
		}
		retry := input
		retry.IdempotencyKey = "different-request-key"
		if _, err := db.adoptPlatformCollaboration(ctx, retry); err != nil {
			t.Fatal(err)
		}
		if out, err := db.adoptPlatformCollaboration(ctx, input); out != nil || err == nil {
			t.Fatal("revoked key reused another row")
		}
	})
	t.Run("database failure is distinct and redacted", func(t *testing.T) {
		db := testServer(t)
		if _, err := db.db.Exec(`CREATE TRIGGER fail_binding BEFORE INSERT ON collaboration_connections
			BEGIN SELECT RAISE(ABORT, 'sensitive database diagnostic'); END`); err != nil {
			t.Fatal(err)
		}
		if out, err := db.adoptPlatformCollaboration(ctx, input); out != nil || err == nil || err.Error() != "collaboration adoption storage write failed" {
			t.Fatalf("expected sanitized storage error, got %v", err)
		}
	})
	for _, bad := range []identity{{Tenant: "re8ch", Subject: owner}, {Tenant: "admin", Subject: "service", PlatformAdmin: true, Service: true}} {
		if _, err = s.adoptPlatformCollaboration(context.WithValue(context.Background(), identityKey{}, bad), input); err == nil {
			t.Fatal("non-human-admin adoption allowed")
		}
	}
	class = "sandbox.runtime.v1"
	input.Apply = false
	if _, err = s.adoptPlatformCollaboration(ctx, input); err == nil {
		t.Fatal("non-mailbox instance accepted")
	}
}

func TestCallerMailboxProjection(t *testing.T) {
	s := testServer(t)
	ctx := context.Background()
	owner := identity{Tenant: "re8ch", Subject: "owner"}
	provider := "credential://stalwart/re8ch/0123456789abcdef0123456789abcdef"
	access := map[string]any{"authorizationState": "WorkloadBindingRequired", "providerCredentialRef": provider, "providerAccountRef": "stalwart-account://a", "accessRef": "account://stalwart/re8ch/mail"}
	status := map[string]any{"phase": "AuthorizationRequired", "observedGeneration": 1, "access": access}
	meta := map[string]any{"generation": 1, "uid": "u", "name": "mail"}
	items := []any{map[string]any{"metadata": meta, "status": status, "spec": map[string]any{"tenantRef": "re8ch", "serviceClass": "collaboration.stalwart.v1", "parameters": map[string]any{"identityUserRef": "owner"}}}}
	_, err := s.db.ExecContext(ctx, `INSERT INTO collaboration_connections(ref,tenant,subject,workload_subject,provider_credential_ref,request_hash,scopes,state,account_id,expires) VALUES('c','re8ch','owner','owner',?,'hash','["mail.read"]','Ready','a',?)`, provider, time.Now().Unix()+3600)
	if err != nil {
		t.Fatal(err)
	}
	check := func(id identity, want bool) {
		t.Helper()
		access["callerConnection"] = "untrusted"
		s.projectMailboxConnections(ctx, id, items)
		if (object(access["callerConnection"])["connectionRef"] == "c") != want || (!want && access["callerConnection"] != nil) || status["phase"] != "AuthorizationRequired" {
			t.Fatal("incorrect caller projection")
		}
	}
	check(owner, true)
	bindings := providerBindings(items, "re8ch", "")
	if len(bindings) != 1 || object(bindings[0]["callerConnection"])["connectionRef"] != "c" {
		t.Fatal("missing caller binding")
	}
	check(identity{Tenant: "re8ch", Subject: "other"}, false)
	check(identity{Tenant: "other", Subject: "owner"}, false)
	meta["generation"] = 2
	check(owner, false)
	meta["generation"] = 1
	for _, set := range []string{"workload_subject='other'", "provider_credential_ref='other'", "account_id='other'", "expires=0", "state='Revoked'"} {
		tx, err := s.db.ExecContext(ctx, "UPDATE collaboration_connections SET workload_subject='owner',provider_credential_ref=?,account_id='a',expires=?,state='Ready' WHERE ref='c'", provider, time.Now().Unix()+3600)
		if err != nil || tx == nil {
			t.Fatal(err)
		}
		if _, err = s.db.ExecContext(ctx, "UPDATE collaboration_connections SET "+set+" WHERE ref='c'"); err != nil {
			t.Fatal(err)
		}
		check(owner, false)
	}
}
