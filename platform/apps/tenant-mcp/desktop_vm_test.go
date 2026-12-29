package main

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"strings"
	"testing"
)

func TestDesktopLifecycle(t *testing.T) {
	type M = map[string]any
	const ref = "re8ch/shop/one"
	const uid = "56b119fe-f6bf-4c21-8084-d75bc8619657"
	name := fmt.Sprintf("catalog-%x", sha256.Sum256([]byte(ref)))[:32]
	var vm M
	var writes int
	allowed := false
	api := func(_ context.Context, method, path string, payload any) (M, error) {
		switch method {
		case "GET":
			switch {
			case strings.HasSuffix(path, "configmaps/catalog-desktop-bindings"):
				return M{"data": M{name + ".service": ref, name + ".disk": "disk", "policy.uid": "deny"}}, nil
			case strings.HasSuffix(path, "persistentvolumeclaims/"+name+"-linux"):
				return M{"metadata": M{"uid": "disk"}, "status": M{"phase": "Bound"}, "spec": M{"volumeMode": "Filesystem"}}, nil
			case strings.HasSuffix(path, "ciliumnetworkpolicies/catalog-desktop-isolation"):
				if !allowed {
					return nil, errExecutorScope
				}
				return M{"metadata": M{"uid": "deny"}, "spec": M{"endpointSelector": M{}, "egressDeny": []any{M{"toEntities": []any{"all"}}}}}, nil
			case path == desktopVMs+"/"+name:
				if vm == nil {
					return nil, kubeResponseError{Status: 404}
				}
				return vm, nil
			}
		case "POST":
			if path != desktopVMs || vm != nil {
				t.Fatal(path)
			}
			vm = object(payload)
			meta := object(vm["metadata"])
			meta["uid"] = uid
			meta["resourceVersion"] = "3"
			guest := object(object(object(vm["spec"])["template"])["spec"])
			if object(object(guest["domain"])["devices"])["autoattachPodInterface"] != false || object(guest["nodeSelector"])[desktopPilot] != "enabled" {
				t.Fatal(guest)
			}
			writes++
			return vm, nil
		case "PUT", "DELETE":
			if path != desktopVMs+"/"+name {
				t.Fatal(path)
			}
			meta := object(object(payload)["metadata"])
			if method == "DELETE" {
				meta = object(object(payload)["preconditions"])
				vm = nil
			}
			if meta["uid"] != uid || meta["resourceVersion"] != "3" {
				t.Fatal(meta)
			}
			writes++
			return vm, nil
		}
		t.Fatalf("unexpected %s %s", method, path)
		return nil, nil
	}
	run := func(action, want string, expected string) {
		t.Helper()
		a := M{"service_ref": ref, "namespace": desktopNS, "name": name, "action": action}
		if expected != "" {
			a["expected_uid"] = expected
		}
		if !desktopArgs(a, ref, name) {
			t.Fatal(a)
		}
		before := writes
		got, e := desktopLifecycle(context.Background(), api, ref, name, a)
		if want == "deny" {
			if !errors.Is(e, errExecutorScope) || writes != before {
				t.Fatal(got, e)
			}
			return
		}
		if e != nil || object(got)["phase"] != want || object(got)["ready"] != (want == "Running") {
			t.Fatal(got, e)
		}
	}
	run("status", "Absent", "")
	run("create", "deny", "")
	allowed = true
	run("create", "Provisioning", "")
	vm["status"] = M{"printableStatus": "Stopped"}
	run("start", "deny", "56b119fe-f6bf-4c21-8084-d75bc8619658")
	run("start", "Starting", uid)
	vm["status"] = M{"printableStatus": "Running", "created": true, "ready": true}
	run("status", "Running", "")
	run("delete", "deny", uid)
	allowed = false
	run("stop", "Stopping", uid)
	vm["status"] = M{"printableStatus": "Stopped"}
	run("delete", "Deleting", uid)
	run("status", "Absent", "")
	if writes != 4 {
		t.Fatal(writes)
	}
}
func TestDesktopBoundary(t *testing.T) {
	for _, id := range []identity{{Tenant: "admin", Role: "admin", NativeAccess: true}, {Tenant: "re8ch", Role: "viewer", NativeAccess: true}, {Tenant: "re8ch", Role: "operator"}} {
		if _, err := (&server{}).executorCall(context.Background(), id, "re8ch/shop/one", "tenant_desktop_vm", map[string]any{}); err == nil {
			t.Fatal(id)
		}
	}
	for k, v := range map[string]any{"name": "other", "namespace": "other", "service_ref": "other", "object": true, "expected_uid": "x", "action": "start"} {
		a := map[string]any{"service_ref": "r", "namespace": desktopNS, "name": "n", "action": "create"}
		a[k] = v
		if desktopArgs(a, "r", "n") {
			t.Fatal(a)
		}
	}
}

func TestDesktopRejectTemplateDrift(t *testing.T) {
	for _, key := range []string{"volumes", "networks", "accessCredentials"} {
		spec := object(desktopGuest("r", "n")["spec"])
		guest := object(object(spec["template"])["spec"])
		guest[key] = []any{map[string]any{"name": "unexpected"}}
		if desktopTemplateMatches(spec, "n") {
			t.Fatal(key)
		}
	}
}

func TestDesktopTopologyDefault(t *testing.T) {
	const key = "kubevirt.io/pci-topology-version"
	for _, tc := range []struct {
		value any
		want  bool
	}{
		{nil, true},
		{map[string]any{}, true},
		{map[string]any{key: "v3"}, true},
		{map[string]any{key: "v2"}, false},
		{map[string]any{key: "v3", "unexpected": "v3"}, false},
		{map[string]any{"unexpected": "v3"}, false},
		{"v3", false},
	} {
		spec := object(desktopGuest("r", "n")["spec"])
		object(object(spec["template"])["metadata"])["annotations"] = tc.value
		if desktopTemplateMatches(spec, "n") != tc.want {
			t.Errorf("unexpected result for annotations %v", tc.value)
		}
	}
}
