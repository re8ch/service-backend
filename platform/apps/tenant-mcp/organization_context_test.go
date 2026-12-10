package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"sync"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestContextRPCURLUsesWriteAuthorityForMutations(t *testing.T) {
	t.Setenv("IDENTITY_REST_URL", "http://identity-ro")
	t.Setenv("IDENTITY_REST_RW_URL", "http://identity-rw")

	for _, name := range []string{
		"select_active_organization",
		"upsert_my_codex_session_agent",
		"end_my_codex_session_agent",
		"prune_expired_codex_session_agents",
		"upsert_my_session_agent",
		"record_my_agent_activity",
	} {
		if got, want := contextRPCURL(name), "http://identity-rw/rpc/"+name; got != want {
			t.Fatalf("contextRPCURL(%q) = %q, want %q", name, got, want)
		}
	}

	if got, want := contextRPCURL("my_agent_directory"), "http://identity-ro/rpc/my_agent_directory"; got != want {
		t.Fatalf("contextRPCURL(read) = %q, want %q", got, want)
	}
}

func TestSelectActiveOrganizationUsesWriteAuthorityAndReadOnlyConfirmation(t *testing.T) {
	active := "re8ch"
	readCalls, writeCalls := 0, 0
	readAuthority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		readCalls++
		if r.URL.Path != "/rpc/my_tenant_runtime_contexts" || r.Header.Get("Authorization") != "Bearer session-token" {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		other := "admin"
		if active == "admin" {
			other = "re8ch"
		}
		writeJSON(w, http.StatusOK, []organizationContext{
			{TenantRef: active, Active: true},
			{TenantRef: other, Active: false},
		})
	}))
	defer readAuthority.Close()
	writeAuthority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		writeCalls++
		if r.URL.Path != "/rpc/select_active_organization" || r.Header.Get("Authorization") != "Bearer session-token" {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		var body map[string]string
		if json.NewDecoder(r.Body).Decode(&body) != nil || body["p_tenant_ref"] != "admin" {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		active = "admin"
		writeJSON(w, http.StatusOK, map[string]any{"tenantRef": active, "active": true})
	}))
	defer writeAuthority.Close()
	t.Setenv("IDENTITY_REST_URL", readAuthority.URL)
	t.Setenv("IDENTITY_REST_RW_URL", writeAuthority.URL)

	ms := mcp.NewServer(&mcp.Implementation{Name: "organization-context-test", Version: "1"}, nil)
	caller := identity{Subject: "user-1", Token: "session-token", Tenant: "re8ch", OrganizationRef: "re8ch"}
	ms.AddReceivingMiddleware(func(next mcp.MethodHandler) mcp.MethodHandler {
		return func(ctx context.Context, method string, request mcp.Request) (mcp.Result, error) {
			return next(context.WithValue(ctx, identityKey{}, caller), method, request)
		}
	})
	(&server{}).registerOrganizationContextTools(ms)
	ctx := context.Background()
	left, right := mcp.NewInMemoryTransports()
	serverSession, err := ms.Connect(ctx, left, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer serverSession.Close()
	client := mcp.NewClient(&mcp.Implementation{Name: "organization-context-client", Version: "1"}, nil)
	clientSession, err := client.Connect(ctx, right, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer clientSession.Close()
	result, err := clientSession.CallTool(ctx, &mcp.CallToolParams{
		Name: "tenant_organization_context_select", Arguments: map[string]any{"tenantRef": "admin"},
	})
	if err != nil || result.IsError {
		t.Fatalf("select failed: result=%+v err=%v", result, err)
	}
	if writeCalls != 1 || readCalls != 1 || active != "admin" {
		t.Fatalf("write calls=%d read calls=%d active=%s", writeCalls, readCalls, active)
	}
}

func TestConcurrentServiceListsRejectPreviousOrganizationAfterSelection(t *testing.T) {
	personal := "personal-11111111-1111-4111-8111-111111111111"
	authority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/rpc/my_tenant_runtime_contexts" || r.Header.Get("Authorization") != "Bearer session-token" {
			w.WriteHeader(http.StatusUnauthorized)
			return
		}
		writeJSON(w, http.StatusOK, []organizationContext{
			{TenantRef: personal, Active: true},
			{TenantRef: "admin", Active: false},
		})
	}))
	defer authority.Close()
	t.Setenv("IDENTITY_REST_URL", authority.URL)

	personalID := identity{Subject: "user-1", Token: "session-token", Tenant: personal, OrganizationRef: personal}
	staleAdminID := identity{Subject: "user-1", Token: "session-token", Tenant: "admin", OrganizationRef: "admin"}
	var group sync.WaitGroup
	errors := make(chan error, 64)
	for index := 0; index < 64; index++ {
		group.Add(1)
		go func(stale bool) {
			defer group.Done()
			id := personalID
			if stale {
				id = staleAdminID
			}
			errors <- requireActiveOrganization(context.Background(), id)
		}(index%2 == 0)
	}
	group.Wait()
	close(errors)
	accepted, rejected := 0, 0
	for err := range errors {
		if err == nil {
			accepted++
		} else {
			rejected++
		}
	}
	if accepted != 32 || rejected != 32 {
		t.Fatalf("active Personal=%d stale Admin rejected=%d, want 32/32", accepted, rejected)
	}
	for _, tool := range []string{"service_instance_list", "service_binding_list"} {
		if err := requireActiveOrganization(context.Background(), staleAdminID); err == nil {
			t.Fatalf("%s accepted the previous Admin organization", tool)
		}
	}
}

func TestActiveOrganizationVerificationFailsClosed(t *testing.T) {
	for name, rows := range map[string][]organizationContext{
		"none":      {{TenantRef: "admin"}},
		"ambiguous": {{TenantRef: "admin", Active: true}, {TenantRef: "re8ch", Active: true}},
		"invalid":   {{TenantRef: "../admin", Active: true}},
	} {
		t.Run(name, func(t *testing.T) {
			authority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
				writeJSON(w, http.StatusOK, rows)
			}))
			defer authority.Close()
			t.Setenv("IDENTITY_REST_URL", authority.URL)
			id := identity{Subject: "user-1", Token: "session-token", Tenant: "admin", OrganizationRef: "admin"}
			if err := requireActiveOrganization(context.Background(), id); err == nil {
				t.Fatal("invalid authority state was accepted")
			}
		})
	}
}
