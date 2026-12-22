package main

import (
	"context"
	"encoding/base64"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func TestExecutorMembershipRPC(t *testing.T) {
	for _, subject := range []string{"789281c2-4061-4e77-b9fd-39d7cec19a86", "99999999-1111-2222-3333-444444444444"} {
		t.Run(subject, func(t *testing.T) {
			tenant := "personal-" + subject
			token := "x." + base64.RawURLEncoding.EncodeToString([]byte(fmt.Sprintf(`{"iss":%q,"aud":"authenticated","sub":%q,"exp":%d}`, supabaseIssuer, subject, time.Now().Unix()+100))) + ".x"
			authority := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				switch r.URL.Path {
				case "/user":
					if r.Header.Get("Authorization") != "Bearer "+token {
						w.WriteHeader(401)
						return
					}
					fmt.Fprintf(w, `{"id":%q}`, subject)
				case "/v1/resolve-supabase":
					if r.Header.Get("X-Tenant-Service-Token") != "test" {
						w.WriteHeader(403)
						return
					}
					fmt.Fprintf(w, `{"tenantRef":%q,"runtimeTenantRef":"personal-standard","defaultNamespace":%q,"role":"admin","nativeAccess":true}`, tenant, tenant+"-default")
				case "/v1/namespaces":
					fmt.Fprint(w, `{"items":[]}`)
				case "/v1/capabilities":
					fmt.Fprintf(w, `{"tenantRef":%q,"grants":[]}`, tenant)
				default:
					w.WriteHeader(404)
				}
			}))
			defer authority.Close()
			t.Setenv("SUPABASE_USER_URL", authority.URL+"/user")
			t.Setenv("TENANT_CONTROL_URL", authority.URL)
			t.Setenv("TENANT_CLAIM_SERVICE_TOKEN", "test")
			t.Setenv("PLATFORM_SESSION_URL", "")
			for org, status := range map[string]int{tenant: 200, "admin": 403, "other": 403} {
				r := httptest.NewRequest("POST", "/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"tenant_self_service_capabilities","arguments":{}}}`))
				r.Header.Set("Authorization", "Bearer "+token)
				r.Header.Set("X-RE8CH-Tenant", org)
				w := httptest.NewRecorder()
				executorMux().ServeHTTP(w, r)
				if w.Code != status || strings.Contains(w.Body.String(), token) || status == 200 && !strings.Contains(w.Body.String(), `"nativeAccess":true`) {
					t.Fatal(org, w.Code, w.Body.String())
				}
			}
		})
	}
}
func TestExecutorRestricted(t *testing.T) {
	s := &server{}
	for _, name := range []string{"platform_kubectl_exec", "tenant_namespace_delete", "tenant_kubernetes_apply", "runtime_image_build", "tenant_claim_create", "service_binding_create"} {
		if _, err := s.executorCall(context.Background(), identity{Tenant: "test", Role: "admin", NativeAccess: true}, "test/project/app", name, map[string]any{"action": "start"}); err == nil {
			t.Fatal(name)
		}
	}
}
func TestExecutorProjection(t *testing.T) {
	id := identity{Tenant: "acme", DefaultNamespace: "acme-default"}
	access := map[string]any{"pullCredentialVerified": true, "pullSecretNamespace": "acme-default", "pullSecretName": "catalog-registry-pull", "project": "acme"}
	row := map[string]any{"metadata": map[string]any{"name": "reg", "generation": 1.0}, "spec": map[string]any{"serviceClass": "registry.harbor.v1", "plan": "build-push", "tenantRef": "acme", "lifecycle": "Requested", "parameters": map[string]any{"project": "acme"}}, "status": map[string]any{"access": access, "phase": "Ready", "observedGeneration": 1.0}}
	args := map[string]any{"resource_ref": "service://acme/reg", "binding_type": "kubernetes:image-pull-secret", "parameters": map[string]any{"namespace": "acme-default", "secretName": "catalog-registry-pull"}}
	if _, e := executorBinding(id, args, row); e != nil {
		t.Fatal(e)
	}
	access["pullSecretNamespace"] = "other"
	if _, e := executorBinding(id, args, row); e == nil {
		t.Fatal("cross-tenant projection")
	}
}

func TestCatalogExposureService(t *testing.T) {
	ref, name := "tenant/project/service", "catalog-example"
	port := map[string]any{"port": 80, "targetPort": "http"}
	selector := map[string]any{"app.kubernetes.io/name": name}
	svc := map[string]any{"metadata": map[string]any{"annotations": map[string]any{"catalog.re8ch.com/service": ref}}, "spec": map[string]any{"type": "ClusterIP", "selector": selector, "ports": []any{port}}}
	if !catalogExposureService(svc, ref, name) || catalogExposureService(svc, ref+"x", name) || catalogExposureService(svc, ref, name+"x") {
		t.Fatal("invalid service ownership check")
	}
	port["targetPort"] = "admin"
	if catalogExposureService(svc, ref, name) {
		t.Fatal("exposed non-HTTP target")
	}
}

func TestExecutorDatabaseRequest(t *testing.T) {
	const ref = "org/demo/app"
	name := executorDatabaseName(ref)
	params := map[string]any{"storageGiB": 1.0}
	spec := map[string]any{"serviceClass": sharedDatabaseClass, "parameters": params, "planRef": "standard"}
	if !executorDatabaseRequest(name, ref, spec) || executorDatabaseRequest(name, "org/demo/b", spec) || executorDatabaseRequest("pg-identity", ref, spec) {
		t.Fatal("wrong service scope")
	}
	for _, v := range []any{0.0, 1.5, 1025.0, "1"} {
		params["storageGiB"] = v
		if executorDatabaseRequest(name, ref, spec) {
			t.Fatal(v)
		}
	}
	params["storageGiB"] = 1.0
	params["role"] = "owner"
	if executorDatabaseRequest(name, ref, spec) {
		t.Fatal("arbitrary role accepted")
	}
}
