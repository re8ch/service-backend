package main

import (
	"encoding/base64"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"
)

const personal = "personal-789281c2-4061-4e77-b9fd-39d7cec19a86"

// fakeCluster serves the few Kubernetes calls the service makes.
type fakeCluster struct {
	sync.Mutex
	objects map[string]map[string]any
	version int
}

func (f *fakeCluster) put(path string, value map[string]any) {
	f.version++
	meta := object(value["metadata"])
	if meta == nil {
		meta = map[string]any{}
		value["metadata"] = meta
	}
	meta["resourceVersion"], meta["uid"] = fmt.Sprint(f.version), "uid-"+path
	raw, _ := json.Marshal(value)
	stored := map[string]any{}
	_ = json.Unmarshal(raw, &stored)
	f.objects[path] = stored
}

func (f *fakeCluster) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	f.Lock()
	defer f.Unlock()
	path := r.URL.Path
	var body map[string]any
	_ = json.NewDecoder(r.Body).Decode(&body)
	current, found := f.objects[path]
	switch r.Method {
	case http.MethodGet:
		if found {
			writeJSON(w, 200, current)
			return
		}
		plural := path[strings.LastIndex(path, "/")+1:]
		if plural != "httproutes" && plural != "tenantnamespaces" {
			writeJSON(w, 404, map[string]any{})
			return
		}
		items := []any{}
		for key, item := range f.objects {
			if strings.Contains(key, "/"+plural+"/") {
				items = append(items, item)
			}
		}
		writeJSON(w, 200, map[string]any{"items": items})
	case http.MethodPost:
		path += "/" + text(body, "metadata", "name")
		if _, exists := f.objects[path]; exists {
			writeJSON(w, 409, map[string]any{})
			return
		}
		f.put(path, body)
		writeJSON(w, 201, f.objects[path])
	case http.MethodPut:
		if !found || text(body, "metadata", "resourceVersion") != text(current, "metadata", "resourceVersion") {
			writeJSON(w, 409, map[string]any{})
			return
		}
		f.put(path, body)
		writeJSON(w, 200, f.objects[path])
	case http.MethodDelete:
		if text(body, "preconditions", "resourceVersion") != text(current, "metadata", "resourceVersion") {
			writeJSON(w, 409, map[string]any{})
			return
		}
		delete(f.objects, path)
		writeJSON(w, 200, map[string]any{})
	}
}

func (f *fakeCluster) tenant(name string, spec map[string]any, namespaces ...string) {
	spec["lifecycle"] = "Active"
	f.put(tenancyAPI+"/tenants/"+name, map[string]any{"spec": spec})
	for _, namespace := range namespaces {
		f.namespace(name, namespace)
	}
}

func (f *fakeCluster) namespace(tenant, namespace string) {
	f.put(tenancyAPI+"/tenantnamespaces/"+namespace, map[string]any{
		"spec": map[string]any{"tenantRef": tenant, "namespaceName": namespace, "operation": "EnsurePresent"}, "status": map[string]any{"phase": "Ready"}})
	f.put("/api/v1/namespaces/"+namespace+"/services/web", map[string]any{"spec": map[string]any{
		"type": "ClusterIP", "selector": map[string]any{"app": "web"}, "ports": []any{map[string]any{"port": 80, "protocol": "TCP"}}}})
}

func granted(namespace string) map[string]any {
	return map[string]any{"namespacePolicy": map[string]any{"defaultNamespace": namespace},
		"grants": []any{map[string]any{"consumableRef": networkGrant, "lifecycle": "Active"}}}
}

func setup(t *testing.T, limits map[string]int) (*exposures, *fakeCluster) {
	cluster := &fakeCluster{objects: map[string]map[string]any{}}
	cluster.tenant("acme", granted("acme-default"), "acme-default", "acme-two")
	cluster.tenant("acme-shop", granted("acme-shop-default"), "acme-shop-default")
	cluster.tenant("ungranted", map[string]any{"namespacePolicy": map[string]any{"defaultNamespace": "ungranted-default"}}, "ungranted-default")
	cluster.tenant("catalog-only", func() map[string]any { s := granted("catalog-only-default"); s["nativeAccess"] = false; return s }(), "catalog-only-default")
	cluster.tenant(personalClass, granted("personal-standard-default"))
	cluster.namespace(personal, personal+"-default")
	server := httptest.NewServer(cluster)
	t.Cleanup(server.Close)
	return &exposures{kube: &kubeClient{base: server.URL, client: server.Client()}, limits: limits}, cluster
}

func operator(tenant string) identity {
	return identity{Subject: "user", Tenant: tenant, Role: "operator"}
}

func publish(t *testing.T, e *exposures, id identity, in publishInput) (map[string]any, error) {
	t.Helper()
	preview, err := e.publish(t.Context(), id, in)
	if err != nil {
		return nil, err
	}
	in.Apply, in.PlanHash = true, preview["planHash"].(string)
	return e.publish(t.Context(), id, in)
}

func wantError(t *testing.T, err error, part string) {
	t.Helper()
	if err == nil || !strings.Contains(err.Error(), part) {
		t.Fatalf("want error with %q, got %v", part, err)
	}
}

var web = publishInput{Name: "web", Service: "web", Port: 80}

func TestPublishUpdateListWithdraw(t *testing.T) {
	e, cluster := setup(t, nil)
	if _, err := e.publish(t.Context(), operator("acme"), web); err != nil {
		t.Fatal(err)
	}
	path := routePath("acme-default", "web")
	if cluster.objects[path] != nil {
		t.Fatal("a preview wrote a route")
	}
	result, err := publish(t, e, operator("acme"), web)
	if err != nil || result["applied"] != true || result["url"] != "https://acme-web.apps.re8ch.com" {
		t.Fatalf("%v %v", result, err)
	}
	object(cluster.objects[path]["metadata"])["annotations"] = map[string]any{"other/controller": "kept", healthPathKey: "/old"}
	changed := web
	changed.Path = "/api"
	if result, err = publish(t, e, operator("acme"), changed); err != nil || result["action"] != "update" {
		t.Fatalf("%v %v", result, err)
	}
	annotations := object(object(cluster.objects[path]["metadata"])["annotations"])
	if annotations["other/controller"] != "kept" || annotations[healthPathKey] != nil {
		t.Fatalf("unexpected annotations %v", annotations)
	}
	listed, err := e.list(t.Context(), operator("acme"))
	if err != nil || len(listed["addresses"].([]map[string]any)) != 1 || listed["addresses"].([]map[string]any)[0]["path"] != "/api" {
		t.Fatalf("%v %v", listed, err)
	}
	preview, err := e.withdraw(t.Context(), operator("acme"), withdrawInput{Name: "web"})
	if err != nil || cluster.objects[path] == nil {
		t.Fatalf("preview must not delete: %v", err)
	}
	if _, err = e.withdraw(t.Context(), operator("acme"), withdrawInput{Name: "web", Apply: true, PlanHash: preview["planHash"].(string)}); err != nil || cluster.objects[path] != nil {
		t.Fatalf("not withdrawn: %v", err)
	}
}

func TestApplyNeedsCurrentPreview(t *testing.T) {
	e, _ := setup(t, nil)
	in := web
	in.Apply = true
	_, err := e.publish(t.Context(), operator("acme"), in)
	wantError(t, err, "planHash")
	if _, err = publish(t, e, operator("acme"), web); err != nil {
		t.Fatal(err)
	}
	stale, _ := e.withdraw(t.Context(), operator("acme"), withdrawInput{Name: "web"})
	if _, err = publish(t, e, operator("acme"), web); err != nil {
		t.Fatal(err)
	}
	_, err = e.withdraw(t.Context(), operator("acme"), withdrawInput{Name: "web", Apply: true, PlanHash: stale["planHash"].(string)})
	wantError(t, err, "planHash")
}

func TestQuotaIsPerTenantAcrossNamespaces(t *testing.T) {
	e, _ := setup(t, map[string]int{"acme": 2})
	other := web
	other.Name, other.Namespace = "two", "acme-two"
	for _, in := range []publishInput{web, other} {
		if _, err := publish(t, e, operator("acme"), in); err != nil {
			t.Fatal(err)
		}
	}
	third := web
	third.Name = "three"
	_, err := publish(t, e, operator("acme"), third)
	wantError(t, err, "all 2 public addresses")
	if _, err = publish(t, e, operator("acme"), web); err != nil {
		t.Fatalf("an update must not need quota: %v", err)
	}
	if e.limit("acme-shop") != defaultLimit {
		t.Fatal("an unlisted tenant must get the default")
	}
}

func TestHostnameCollisionIsRefused(t *testing.T) {
	e, _ := setup(t, nil)
	ambiguous := web
	ambiguous.Name = "shop-web"
	if _, err := publish(t, e, operator("acme"), ambiguous); err != nil {
		t.Fatal(err)
	}
	_, err := publish(t, e, operator("acme-shop"), web)
	wantError(t, err, "already in use")
	if strings.Contains(err.Error(), "acme-default") {
		t.Fatal("the error names the holder")
	}
	again := ambiguous
	again.Namespace = "acme-two"
	_, err = publish(t, e, operator("acme"), again)
	wantError(t, err, "already in use")
}

func TestConcurrentClaimsOfOneHostname(t *testing.T) {
	e, cluster := setup(t, nil)
	first, second := web, web
	first.Name = "shop-web"
	a, _ := e.publish(t.Context(), operator("acme"), first)
	b, _ := e.publish(t.Context(), operator("acme-shop"), second)
	first.Apply, first.PlanHash = true, a["planHash"].(string)
	second.Apply, second.PlanHash = true, b["planHash"].(string)
	var wg sync.WaitGroup
	errs := make([]error, 2)
	wg.Add(2)
	go func() { defer wg.Done(); _, errs[0] = e.publish(t.Context(), operator("acme"), first) }()
	go func() { defer wg.Done(); _, errs[1] = e.publish(t.Context(), operator("acme-shop"), second) }()
	wg.Wait()
	if (errs[0] == nil) == (errs[1] == nil) {
		t.Fatalf("exactly one claim must win: %v", errs)
	}
	count := 0
	for path := range cluster.objects {
		if strings.Contains(path, "/httproutes/") {
			count++
		}
	}
	if count != 1 {
		t.Fatalf("%d routes", count)
	}
}

func TestRefusals(t *testing.T) {
	e, cluster := setup(t, nil)
	cluster.put(routePath("acme-default", "platform"), map[string]any{"metadata": map[string]any{"name": "platform", "namespace": "acme-default"}, "spec": map[string]any{"hostnames": []any{"platform.re8ch.com"}}})
	cluster.put("/api/v1/namespaces/acme-default/services/external", map[string]any{"spec": map[string]any{"type": "ExternalName", "externalName": "x"}})
	with := func(change func(*publishInput)) publishInput { in := web; change(&in); return in }
	for name, test := range map[string]struct {
		id   identity
		in   publishInput
		want string
	}{
		"viewer":            {identity{Subject: "u", Tenant: "acme", Role: "viewer"}, web, "operator or admin"},
		"foreign namespace": {operator("acme"), with(func(i *publishInput) { i.Namespace = "acme-shop-default" }), "not a ready namespace"},
		"no grant":          {operator("ungranted"), web, "no active network.tenant.v1"},
		"catalog only":      {operator("catalog-only"), web, "Catalog only"},
		"admin tenant":      {operator("admin"), web, "cannot hold"},
		"shared class":      {operator(personalClass), web, "cannot hold"},
		"unknown tenant":    {operator("nobody"), web, "no runtime"},
		"unmanaged route":   {operator("acme"), with(func(i *publishInput) { i.Name = "platform" }), "not a managed address"},
		"missing service":   {operator("acme"), with(func(i *publishInput) { i.Service = "gone" }), "does not exist"},
		"external service":  {operator("acme"), with(func(i *publishInput) { i.Service = "external" }), "ClusterIP"},
		"undeclared port":   {operator("acme"), with(func(i *publishInput) { i.Port = 81 }), "does not declare"},
		"traversal name":    {operator("acme"), with(func(i *publishInput) { i.Name = "../x" }), "invalid address"},
		"bad path":          {operator("acme"), with(func(i *publishInput) { i.Path = "/a b" }), "invalid HTTP path"},
	} {
		t.Run(name, func(t *testing.T) {
			_, err := e.publish(t.Context(), test.id, test.in)
			wantError(t, err, test.want)
		})
	}
	_, err := e.withdraw(t.Context(), operator("acme"), withdrawInput{Name: "platform"})
	wantError(t, err, "no managed address")
}

func TestPersonalOrganizationUsesSharedClass(t *testing.T) {
	e, _ := setup(t, nil)
	in := web
	in.Name = "catalog-b2fb92c28266f6bc5bec863f"
	result, err := publish(t, e, operator(personal), in)
	// The live hostname that tenant-control derived for this route.
	if err != nil || result["url"] != "https://"+personal+"-catalog-da63cce2.apps.re8ch.com" {
		t.Fatalf("%v %v", result, err)
	}
}

func TestRouteState(t *testing.T) {
	route := func(generation, observed int, status string) map[string]any {
		conditions := []any{}
		for _, kind := range []string{"Accepted", "ResolvedRefs"} {
			conditions = append(conditions, map[string]any{"type": kind, "status": status, "observedGeneration": observed})
		}
		return map[string]any{"metadata": map[string]any{"generation": generation}, "status": map[string]any{"parents": []any{map[string]any{"conditions": conditions}}}}
	}
	for want, value := range map[string]map[string]any{"Ready": route(2, 2, "True"), "Failed": route(2, 2, "False"), "Pending": route(2, 1, "True")} {
		if state, _ := routeState(value); state != want {
			t.Fatalf("want %s, got %s", want, state)
		}
	}
	if state, _ := routeState(map[string]any{}); state != "Pending" {
		t.Fatal("a route without status is not ready")
	}
}

func TestParseLimits(t *testing.T) {
	if limits, err := parseLimits(`{"re8ch":20}`); err != nil || limits["re8ch"] != 20 {
		t.Fatal(limits, err)
	}
	for _, raw := range []string{`{"a":0}`, `{"a":51}`, `{"A":3}`, `[]`, `{"a":"3"}`} {
		if _, err := parseLimits(raw); err == nil {
			t.Fatalf("accepted %s", raw)
		}
	}
}

func TestEntryNeedsAVerifiedUser(t *testing.T) {
	contexts := `[{"tenant_ref":"acme","tenant_role":"operator","is_active":true}]`
	idp := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/user":
			fmt.Fprint(w, `{"id":"user"}`)
		case "/contexts":
			fmt.Fprint(w, contexts)
		}
	}))
	defer idp.Close()
	authority, err := newIdentityAuthority(idp.URL+"/user", idp.URL+"/contexts")
	if err != nil {
		t.Fatal(err)
	}
	authority.client.Transport = idp.Client().Transport
	e, _ := setup(t, nil)
	handler := e.handler("https://exposure.example/mcp", authority)
	token := func(sub string) string {
		claims, _ := json.Marshal(map[string]any{"iss": pgIdentityIssuer, "sub": sub, "aud": "authenticated", "exp": time.Now().Add(time.Hour).Unix()})
		return "h." + base64.RawURLEncoding.EncodeToString(claims) + ".s"
	}
	call := func(bearer string) *httptest.ResponseRecorder {
		request := httptest.NewRequest(http.MethodPost, "/mcp", strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"public_address_list","arguments":{}}}`))
		request.Header.Set("Content-Type", "application/json")
		request.Header.Set("Accept", "application/json, text/event-stream")
		if bearer != "" {
			request.Header.Set("Authorization", "Bearer "+bearer)
		}
		response := httptest.NewRecorder()
		handler.ServeHTTP(response, request)
		return response
	}
	for _, bearer := range []string{"", "opaque", token("someone-else")} {
		if response := call(bearer); response.Code != 401 || !strings.Contains(response.Header().Get("WWW-Authenticate"), "https://exposure.example/.well-known/") {
			t.Fatalf("%q got %d", bearer, response.Code)
		}
	}
	if response := call(token("user")); response.Code != 200 || !strings.Contains(response.Body.String(), `"tenantRef":"acme"`) {
		t.Fatalf("%d %s", response.Code, response.Body)
	}
	contexts = `[{"tenant_ref":"acme","is_active":true},{"tenant_ref":"b","is_active":true}]`
	if response := call(token("user")); response.Code != 401 {
		t.Fatalf("two active organizations got %d", response.Code)
	}
}
