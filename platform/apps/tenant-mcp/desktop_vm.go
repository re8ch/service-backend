package main

import (
	"context"
	"errors"
	"reflect"

	"github.com/google/uuid"
)

const desktopNS = "re8ch-desktop"
const desktopVMs = "/apis/kubevirt.io/v1/namespaces/" + desktopNS + "/virtualmachines"
const desktopOwner = "catalog.re8ch.com/service"
const desktopPilot = "re8ch.com.node-restriction.kubernetes.io/desktop-pilot"

type desktopAPI func(context.Context, string, string, any) (map[string]any, error)

func desktopUID(value any) bool {
	uid, ok := value.(string)
	v, e := uuid.Parse(uid)
	return ok && e == nil && v != uuid.Nil && v.String() == uid
}

func desktopArgs(a map[string]any, ref, name string) bool {
	if a["namespace"] != desktopNS || a["service_ref"] != ref || a["name"] != name {
		return false
	}
	switch a["action"] {
	case "create", "status":
		return len(a) == 4
	case "network_attach", "network_detach":
		return ref == pilotService && name == pilotVM && len(a) == 5 && desktopUID(a["expected_uid"])
	case "start", "stop", "delete":
		return len(a) == 5 && desktopUID(a["expected_uid"])
	}
	return false
}

// The private executor constructs the entire guest. No manifest, cloud-init,
// host path, extra device or network interface comes from the caller.
func desktopGuest(ref, name string) map[string]any {
	type M = map[string]any
	return M{"apiVersion": "kubevirt.io/v1", "kind": "VirtualMachine",
		"metadata": M{"namespace": desktopNS, "name": name, "annotations": M{desktopOwner: ref}},
		"spec": M{"runStrategy": "Halted", "template": M{
			"metadata": M{"labels": M{"catalog.re8ch.com/desktop": name}},
			"spec": M{"nodeSelector": M{desktopPilot: "enabled", "kubernetes.io/hostname": "r640"},
				"domain": M{"resources": M{"requests": M{"memory": "4Gi", "cpu": "1"}, "limits": M{"memory": "4Gi", "cpu": "2"}},
					"devices": M{"autoattachPodInterface": false, "disks": []any{M{"name": "root", "disk": M{"bus": "virtio"}}}}},
				"volumes": []any{M{"name": "root", "persistentVolumeClaim": M{"claimName": name + "-linux"}}},
			}}}}
}

// The disk and Pillars deny policy are provisioned separately. Bind to their
// approved UIDs outside the tenant namespace, never to tenant labels alone.
func desktopInputs(ctx context.Context, api desktopAPI, ref, name string, online bool) error {
	approval, e := api(ctx, "GET", "/api/v1/namespaces/tenant-infrastructure/configmaps/catalog-desktop-bindings", nil)
	if e != nil {
		return e
	}
	data := object(approval["data"])
	disk, e := api(ctx, "GET", "/api/v1/namespaces/"+desktopNS+"/persistentvolumeclaims/"+name+"-linux", nil)
	if e != nil {
		return e
	}
	meta := object(disk["metadata"])
	if data[name+".service"] != ref || asString(meta, "uid") == "" || meta["uid"] != data[name+".disk"] || meta["deletionTimestamp"] != nil || len(slice(meta["ownerReferences"])) != 0 || object(disk["status"])["phase"] != "Bound" || object(disk["spec"])["volumeMode"] != "Filesystem" {
		return errExecutorScope
	}
	policy, e := api(ctx, "GET", "/apis/cilium.io/v2/namespaces/"+desktopNS+"/ciliumnetworkpolicies/catalog-desktop-isolation", nil)
	if e != nil {
		return e
	}
	pm := object(policy["metadata"])
	spec := object(policy["spec"])
	deny := []any{map[string]any{"toEntities": []any{"all"}}}
	if asString(pm, "uid") == "" || pm["uid"] != data["policy.uid"] || pm["deletionTimestamp"] != nil {
		return errExecutorScope
	}
	if online {
		if ref != pilotService || name != pilotVM || approval["immutable"] != true || object(approval["metadata"])["deletionTimestamp"] != nil || !desktopRelayPolicy(policy) {
			return errExecutorScope
		}
		return nil
	}
	if policy["specs"] != nil || !reflect.DeepEqual(spec["endpointSelector"], map[string]any{}) || !reflect.DeepEqual(spec["egressDeny"], deny) {
		return errExecutorScope
	}
	return nil
}

// Revalidate the stored template before starting an existing guest. Admission
// may add hardware defaults but must not change its identity or attachments.
func desktopTemplateMatches(spec map[string]any, name string) bool {
	tmpl := object(spec["template"])
	guest := object(tmpl["spec"])
	domain := object(guest["domain"])
	devices := object(domain["devices"])
	if raw := object(tmpl["metadata"])["annotations"]; raw != nil {
		annotations, ok := raw.(map[string]any)
		if !ok || (len(annotations) != 0 && (len(annotations) != 1 || annotations["kubevirt.io/pci-topology-version"] != "v3")) {
			return false
		}
	}
	volumes := slice(guest["volumes"])
	if len(volumes) != 1 || len(slice(spec["dataVolumeTemplates"])) != 0 || spec["instancetype"] != nil || spec["preference"] != nil {
		return false
	}
	root := object(volumes[0])
	return len(root) == 2 && root["name"] == "root" && object(root["persistentVolumeClaim"])["claimName"] == name+"-linux" &&
		object(object(tmpl["metadata"])["labels"])["catalog.re8ch.com/desktop"] == name &&
		object(guest["nodeSelector"])[desktopPilot] == "enabled" && object(guest["nodeSelector"])["kubernetes.io/hostname"] == "r640" &&
		devices["autoattachPodInterface"] == false && len(slice(guest["networks"])) == 0 &&
		len(slice(devices["interfaces"])) == 0 && len(slice(devices["hostDevices"])) == 0 && len(slice(devices["gpus"])) == 0 &&
		len(slice(guest["accessCredentials"])) == 0 && len(slice(guest["resourceClaims"])) == 0
}

func desktopLifecycle(ctx context.Context, api desktopAPI, ref, name string, a map[string]any) (any, error) {
	type M = map[string]any
	path := desktopVMs + "/" + name
	reply := func(uid, phase string) M {
		return M{"tenantRef": "re8ch", "namespace": desktopNS, "name": name, "serviceRef": ref, "uid": uid, "phase": phase, "ready": phase == "Running"}
	}
	action := a["action"]
	vm, e := api(ctx, "GET", path, nil)
	if e != nil {
		var k kubeResponseError
		if !errors.As(e, &k) || k.Status != 404 {
			return nil, e
		}
		if action == "status" {
			return reply("", "Absent"), nil
		}
		if action != "create" {
			return nil, errExecutorScope
		}
		if e = desktopInputs(ctx, api, ref, name, false); e != nil {
			return nil, e
		}
		vm, e = api(ctx, "POST", desktopVMs, desktopGuest(ref, name))
		if e != nil {
			return nil, e
		}
	}
	meta := object(vm["metadata"])
	uid, rv := asString(meta, "uid"), asString(meta, "resourceVersion")
	if meta["name"] != name || meta["namespace"] != desktopNS || object(meta["annotations"])[desktopOwner] != ref || uid == "" || rv == "" {
		return nil, errExecutorScope
	}
	spec, status := object(vm["spec"]), object(vm["status"])
	phase := "Provisioning"
	switch {
	case meta["deletionTimestamp"] != nil:
		phase = "Deleting"
	case status["printableStatus"] == "Stopped" && status["created"] != true && spec["runStrategy"] == "Halted":
		phase = "Stopped"
	case status["printableStatus"] == "Running" && status["ready"] == true && spec["runStrategy"] == "Always":
		phase = "Running"
	case status["printableStatus"] == "CrashLoopBackOff" || status["printableStatus"] == "ErrorUnschedulable":
		phase = "Error"
	case spec["runStrategy"] == "Halted" && status["created"] == true:
		phase = "Stopping"
	case spec["runStrategy"] == "Always":
		phase = "Starting"
	}
	if action == "status" || action == "create" && (phase == "Provisioning" || phase == "Stopped") {
		return reply(uid, phase), nil
	}
	if a["expected_uid"] != uid || phase == "Deleting" {
		return nil, errExecutorScope
	}
	switch action {
	case "network_attach", "network_detach":
		if phase != "Stopped" || ref != pilotService || name != pilotVM {
			return nil, errExecutorScope
		}
		mode, err := changeDesktopNetwork(ctx, api, vm, action == "network_attach")
		if err != nil {
			return nil, err
		}
		result := reply(uid, phase)
		result["networkMode"] = mode
		return result, nil
	case "delete":
		if phase != "Stopped" {
			return nil, errExecutorScope
		}
		_, e = api(ctx, "DELETE", path, M{"apiVersion": "v1", "kind": "DeleteOptions", "propagationPolicy": "Foreground", "preconditions": M{"uid": uid, "resourceVersion": rv}})
		if e != nil {
			return nil, e
		}
		return reply(uid, "Deleting"), nil
	case "start", "stop":
		if action == "start" {
			if phase == "Running" || phase == "Starting" {
				return reply(uid, phase), nil
			}
			pilot := ref == pilotService && name == pilotVM
			online := pilot && migratedPilotTemplate(spec, true)
			if pilot && !online && !pilotTemplate(spec, false) {
				return nil, errExecutorScope
			}
			if phase != "Stopped" || (!online && !desktopTemplateMatches(spec, name)) {
				return nil, errExecutorScope
			}
			if e = desktopInputs(ctx, api, ref, name, online); e != nil {
				return nil, e
			}
			spec["runStrategy"] = "Always"
			phase = "Starting"
		} else {
			if phase == "Stopped" || phase == "Stopping" {
				return reply(uid, phase), nil
			}
			spec["runStrategy"] = "Halted"
			phase = "Stopping"
		}
		// A full replace binds the change to both observed UID and resourceVersion.
		delete(vm, "status")
		delete(meta, "managedFields")
		if _, e = api(ctx, "PUT", path, vm); e != nil {
			return nil, e
		}
		return reply(uid, phase), nil
	}
	return nil, errExecutorScope
}
