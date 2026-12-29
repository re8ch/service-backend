package main

import (
	"context"
	"encoding/json"
	"reflect"
	"strings"
	"testing"
)

func TestDesktopNetworkPilot(t *testing.T) {
	type M = map[string]any
	const uid = "56b119fe-f6bf-4c21-8084-d75bc8619657"
	vm := desktopGuest(pilotService, pilotVM)
	meta := object(vm["metadata"])
	meta["uid"] = uid
	meta["resourceVersion"] = "41"
	spec := object(vm["spec"])
	template := object(spec["template"])
	object(template["metadata"])["annotations"] = M{"kubevirt.io/pci-topology-version": "v3"}
	guest := object(template["spec"])
	guest["architecture"] = "amd64"
	domain := object(guest["domain"])
	domain["firmware"] = M{"uuid": uid, "serial": uid}
	domain["machine"] = M{"type": "q35"}
	stopped := M{"printableStatus": "Stopped"}
	vm["status"] = stopped
	var rules []any
	if err := json.Unmarshal(pilotNetworkPolicy, &rules); err != nil {
		t.Fatal(err)
	}
	valid := M{"type": "Valid", "status": "True"}
	policy := M{"metadata": M{"uid": "policy"}, "specs": rules, "status": M{"conditions": []any{valid}}}
	approval := M{"immutable": true, "data": M{pilotVM + ".service": pilotService, pilotVM + ".disk": "disk", "policy.uid": "policy"}}
	writes := 0
	drift := false
	api := func(_ context.Context, method, path string, payload any) (M, error) {
		switch {
		case method == "GET" && path == desktopVMs+"/"+pilotVM:
			return vm, nil
		case method == "GET" && strings.HasSuffix(path, "configmaps/catalog-desktop-bindings"):
			return approval, nil
		case method == "GET" && strings.HasSuffix(path, "persistentvolumeclaims/"+pilotVM+"-linux"):
			return M{"metadata": M{"uid": "disk"}, "spec": M{"volumeMode": "Filesystem"}, "status": M{"phase": "Bound"}}, nil
		case method == "GET" && strings.HasSuffix(path, "ciliumnetworkpolicies/catalog-desktop-isolation"):
			return policy, nil
		case method == "PUT" && path == desktopVMs+"/"+pilotVM:
			writes++
			got := object(payload)
			if object(got["metadata"])["uid"] != uid || object(got["metadata"])["resourceVersion"] != "41" || got["status"] != nil {
				t.Fatal(got)
			}
			vm["status"] = stopped
			if drift {
				return M{}, nil
			}
			return vm, nil
		}
		t.Fatal(method, path)
		return nil, nil
	}
	call := func(action, want string, delta int) {
		t.Helper()
		args := M{"service_ref": pilotService, "namespace": desktopNS, "name": pilotVM, "action": action, "expected_uid": uid}
		if !desktopArgs(args, pilotService, pilotVM) {
			t.Fatal(args)
		}
		before := writes
		row, err := desktopLifecycle(context.Background(), api, pilotService, pilotVM, args)
		if writes != before+delta {
			t.Fatal(action, err, writes)
		}
		if want == "deny" {
			if err == nil {
				t.Fatal(row)
			}
			return
		}
		if err != nil || object(row)["uid"] != uid {
			t.Fatal(row, err)
		}
		if action == "start" {
			if object(row)["phase"] != "Starting" {
				t.Fatal(row)
			}
			return
		}
		if object(row)["networkMode"] != want || object(row)["phase"] != "Stopped" || !migratedPilotTemplate(spec, want == "google-relay") {
			t.Fatal(row)
		}
	}
	stopped["created"] = true
	call("network_attach", "deny", 0)
	delete(stopped, "created")
	// A legacy disconnected guest can acquire absolute pointing without ingress
	// or egress, including while the relay is unavailable.
	valid["status"] = "False"
	devices := object(domain["devices"])
	call("network_detach", "offline", 1)
	call("network_detach", "offline", 0)
	tablet := []any{M{"name": "pointer", "type": "tablet", "bus": "usb"}}
	if !reflect.DeepEqual(devices["inputs"], tablet) || devices["interfaces"] != nil || guest["networks"] != nil {
		t.Fatal(devices)
	}
	for _, invalid := range []any{nil, []any{}, []any{M{"name": "pointer", "type": "tablet", "bus": "virtio"}}, []any{tablet[0], tablet[0]}} {
		devices["inputs"] = invalid
		call("network_detach", "deny", 0)
		call("start", "deny", 0)
	}
	delete(devices, "inputs")
	call("network_attach", "deny", 0)
	valid["status"] = "True"
	approval["immutable"] = false
	call("network_attach", "deny", 0)
	approval["immutable"] = true
	policy["spec"] = M{}
	call("network_attach", "deny", 0)
	delete(policy, "spec")
	policy["specs"] = append(rules, M{"endpointSelector": M{}})
	call("network_attach", "deny", 0)
	policy["specs"] = rules
	meta["uid"] = "stale"
	call("network_attach", "deny", 0)
	meta["uid"] = uid
	call("network_attach", "google-relay", 1)
	call("network_attach", "google-relay", 0)
	guest["networks"] = []any{M{"name": "default", "multus": M{"networkName": "other"}}}
	call("start", "deny", 0)
	call("network_detach", "deny", 0)
	setDesktopNIC(spec, true)
	delete(devices, "inputs")
	call("start", "deny", 0)
	object(policy["metadata"])["uid"] = "other"
	call("start", "deny", 0)
	call("network_detach", "offline", 1)
	call("network_detach", "offline", 0)
	if !reflect.DeepEqual(devices["inputs"], tablet) {
		t.Fatal(devices)
	}
	object(policy["metadata"])["uid"] = "policy"
	drift = true
	call("network_attach", "deny", 1)
	drift = false
	call("start", "Starting", 1)
	call("network_detach", "deny", 0)
}

func TestDesktopNetworkScope(t *testing.T) {
	for _, action := range []string{"network_attach", "network_detach"} {
		args := map[string]any{"namespace": desktopNS, "action": action, "name": pilotVM, "service_ref": pilotService}
		if desktopArgs(args, pilotService, pilotVM) {
			t.Fatal(args)
		}
		args["expected_uid"] = "56b119fe-f6bf-4c21-8084-d75bc8619657"
		args["network"] = "custom"
		if desktopArgs(args, pilotService, pilotVM) {
			t.Fatal(args)
		}
		delete(args, "network")
		args["service_ref"] = "re8ch/merchant/other"
		if desktopArgs(args, "re8ch/merchant/other", pilotVM) {
			t.Fatal(args)
		}
	}
}
