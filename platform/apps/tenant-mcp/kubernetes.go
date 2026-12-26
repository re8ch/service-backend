package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// Match the existing Cloud writer's stable SSA owner. A different preview owner
// falsely conflicts when updating a field this same tool previously created.
const nativeKubernetesApplyFieldManager = "re8ch-cloud-platform"

var tenantApplyKinds = map[string]bool{
	"v1/ConfigMap": true, "v1/PersistentVolumeClaim": true, "v1/Service": true, "v1/ServiceAccount": true,
	"apps/v1/Deployment": true, "apps/v1/StatefulSet": true, "apps/v1/DaemonSet": true,
	"batch/v1/Job": true, "batch/v1/CronJob": true, "autoscaling/v2/HorizontalPodAutoscaler": true,
	"policy/v1/PodDisruptionBudget": true, "rbac.authorization.k8s.io/v1/Role": true, "rbac.authorization.k8s.io/v1/RoleBinding": true,
}

var tenantReadKinds = map[string]bool{
	"configmap": true, "persistentvolumeclaim": true, "service": true, "serviceaccount": true,
	"deployment": true, "statefulset": true, "daemonset": true, "job": true, "cronjob": true,
	"horizontalpodautoscaler": true, "poddisruptionbudget": true, "role": true, "rolebinding": true,
	"pod": true, "pods": true, "event": true, "events": true, "endpoint": true, "endpoints": true, "replicaset": true, "replicasets": true,
}

func tenantMutableKind(kind string) bool {
	for gvk := range tenantApplyKinds {
		if strings.EqualFold(gvk[strings.LastIndexByte(gvk, '/')+1:], kind) {
			return true
		}
	}
	return false
}

func hasSecretPayload(manifest map[string]any) bool {
	if !strings.EqualFold(asString(manifest, "kind"), "Secret") {
		return false
	}
	_, hasData := manifest["data"]
	_, hasStringData := manifest["stringData"]
	return hasData || hasStringData
}

func (s *server) registerKubernetesTools(ms *mcp.Server) {
	definitions, err := legacyDefinitions()
	if err != nil {
		panic(err)
	}
	for _, name := range []string{"tenant_kubernetes_get", "tenant_kubernetes_apply", "tenant_kubernetes_delete"} {
		definition := definitions[name]
		if definition.Name == "" {
			panic("missing tenant schema: " + name)
		}
		mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations(name), Name: name, Description: definition.Description, InputSchema: definition.InputSchema}, func(ctx context.Context, _ *mcp.CallToolRequest, args map[string]any) (*mcp.CallToolResult, any, error) {
			id, err := identityFrom(ctx)
			if err != nil {
				return nil, nil, err
			}
			if id.PlatformAdmin && id.Tenant == "admin" {
				if _, present := args["external_inputs"]; present {
					return nil, nil, errInputs
				}
				return s.callMetaKubernetes(ctx, name, args)
			}
			if !id.NativeAccess {
				return nil, nil, errors.New("native Kubernetes access is not enabled for this managed tenant plan; use tenant_claim, tenant_exposure, and service_instance tools")
			}
			value, err := s.callKubernetes(ctx, id, name, args)
			return nil, value, err
		})
	}
}

// callMetaKubernetes preserves the existing tenant_kubernetes_* interface while
// selecting the direct platform backend for the verified Admin Meta tenant.
// Ordinary tenants continue through callKubernetes and its Ready-namespace,
// grant, kind and workload-policy boundaries.
func (s *server) callMetaKubernetes(ctx context.Context, name string, args map[string]any) (*mcp.CallToolResult, any, error) {
	callNative := func(tool string, arguments map[string]any) (*mcp.CallToolResult, any, error) {
		result, err := callNativePlatformTool(ctx, s, tool, arguments)
		return result, nil, err
	}
	namespace := strings.TrimSpace(asString(args, "namespace"))
	if namespace != "" && !validKubernetesName(namespace) {
		return nil, nil, errors.New("invalid Kubernetes namespace")
	}
	if name == "tenant_kubernetes_get" {
		resource := strings.ToLower(strings.TrimSpace(asString(args, "kind")))
		if !platformResourceName.MatchString(resource) {
			return nil, nil, errors.New("kind must be a Kubernetes API resource name")
		}
		base := strings.Split(resource, ".")[0]
		if base == "secret" || base == "secrets" {
			return nil, nil, errors.New("Secret values are not readable; use tenant_secret_metadata_list")
		}
		argv := []string{"get", resource}
		if target := strings.TrimSpace(asString(args, "name")); target != "" {
			if !validKubernetesName(target) {
				return nil, nil, errors.New("invalid Kubernetes resource name")
			}
			argv = append(argv, target)
		} else if namespace == "" {
			argv = append(argv, "--all-namespaces")
		}
		if namespace != "" {
			argv = append(argv, "--namespace", namespace)
		}
		argv = append(argv, "--show-managed-fields=false", "-o", "json")
		return callNative("kubectl.exec", map[string]any{"argv": argv, "timeout": 120})
	}
	if name == "tenant_kubernetes_apply" {
		manifest := object(args["object"])
		metadata := object(manifest["metadata"])
		if asString(manifest, "apiVersion") == "" || asString(manifest, "kind") == "" || !validKubernetesName(asString(metadata, "name")) {
			return nil, nil, errors.New("object apiVersion, kind and metadata.name are required")
		}
		if selected := asString(metadata, "namespace"); selected != "" {
			if namespace != "" && namespace != selected {
				return nil, nil, errors.New("namespace and object metadata.namespace differ")
			}
			if !validKubernetesName(selected) {
				return nil, nil, errors.New("invalid object namespace")
			}
			namespace = selected
		} else if namespace != "" {
			metadata["namespace"] = namespace
			manifest["metadata"] = metadata
		}
		if hasSecretPayload(manifest) {
			return nil, nil, errors.New("Secret payloads require an approved write-only credential broker")
		}
		if !flag(args, "apply", false) {
			serialized, _ := json.Marshal(manifest)
			return callNative("kubectl.exec", map[string]any{"argv": []string{"apply", "--server-side", "--dry-run=server", "--field-manager=" + nativeKubernetesApplyFieldManager, "-f", "-", "-o", "name"}, "stdin": string(serialized), "timeout": 180})
		}
		arguments := map[string]any{"resource": strings.ToLower(asString(manifest, "kind")), "name": asString(metadata, "name"), "manifest": manifest}
		if namespace != "" {
			arguments["namespace"] = namespace
		}
		return callNative("kube.resource.apply", arguments)
	}
	resource := strings.ToLower(strings.TrimSpace(asString(args, "kind")))
	target := strings.TrimSpace(asString(args, "name"))
	if !platformResourceName.MatchString(resource) || !validKubernetesName(target) {
		return nil, nil, errors.New("valid kind and name are required")
	}
	arguments := map[string]any{"resource": resource, "name": target}
	argv := []string{"delete", resource, target, "--dry-run=server", "-o", "name"}
	if namespace != "" {
		arguments["namespace"] = namespace
		argv = append(argv, "--namespace", namespace)
	}
	if !flag(args, "apply", false) {
		return callNative("kubectl.exec", map[string]any{"argv": argv, "timeout": 120})
	}
	return callNative("kube.resource.delete", arguments)
}

func readyNamespace(ctx context.Context, tenant, namespace string) error {
	value, err := controlRequest(ctx, tenant, "/v1/namespaces")
	if err != nil {
		return err
	}
	for _, owned := range readyTenantNamespaces(value, tenant) {
		if owned == namespace {
			return nil
		}
	}
	return errors.New("namespace is not a Ready namespace owned by the authenticated tenant")
}

func readyTenantNamespaces(value map[string]any, tenant string) []string {
	namespaces := []string{}
	seen := map[string]bool{}
	for _, raw := range slice(value["items"]) {
		item := object(raw)
		spec, status := object(item["spec"]), object(item["status"])
		if spec["tenantRef"] != tenant || spec["operation"] != "EnsurePresent" || status["phase"] != "Ready" {
			continue
		}
		namespace := asString(spec, "namespaceName")
		if !validKubernetesName(namespace) || seen[namespace] {
			continue
		}
		if expiration := asString(spec, "expiresAt"); expiration != "" {
			ends, err := parseTime(expiration)
			if err != nil || !ends.After(time.Now()) {
				continue
			}
		}
		seen[namespace] = true
		namespaces = append(namespaces, namespace)
	}
	return namespaces
}

func validateTenantObject(obj map[string]any, namespace string) error {
	kind := asString(obj, "kind")
	metadata := object(obj["metadata"])
	if selected := asString(metadata, "namespace"); selected != "" && selected != namespace {
		return errors.New("object namespace is outside the authenticated tenant")
	}
	if kind == "Role" {
		if err := validateTenantRoleRules(obj); err != nil {
			return err
		}
	}
	if kind == "RoleBinding" {
		subjects := slice(obj["subjects"])
		if len(subjects) == 0 {
			return errors.New("tenant RoleBinding requires a ServiceAccount subject")
		}
		for _, raw := range subjects {
			subject := object(raw)
			if subject["kind"] != "ServiceAccount" || !validKubernetesName(asString(subject, "name")) || asString(subject, "apiGroup") != "" {
				return errors.New("tenant RoleBinding subjects must be local ServiceAccounts")
			}
			selected := asString(subject, "namespace")
			if selected != "" && selected != namespace {
				return errors.New("cross-namespace service account binding is denied")
			}
		}
		roleRef := object(obj["roleRef"])
		if roleRef["kind"] != "Role" || !validKubernetesName(asString(roleRef, "name")) || roleRef["apiGroup"] != "rbac.authorization.k8s.io" {
			return errors.New("tenant RoleBinding must reference a local Role")
		}
	}
	if kind == "Service" {
		service := object(obj["spec"])
		if service["type"] != nil && service["type"] != "" && service["type"] != "ClusterIP" {
			return errors.New("public or external service types require the shared PublicEdge service")
		}
		if len(slice(service["externalIPs"])) > 0 {
			return errors.New("Service externalIPs bypass the shared PublicEdge service")
		}
	}
	if kind == "PersistentVolumeClaim" {
		spec := object(obj["spec"])
		if !validKubernetesName(asString(spec, "storageClassName")) {
			return errors.New("tenant PVC requires an explicit storage class")
		}
		if asString(spec, "volumeName") != "" || spec["selector"] != nil {
			return errors.New("tenant PVC cannot select or bind an existing persistent volume")
		}
		for _, field := range []string{"dataSource", "dataSourceRef"} {
			if source := object(spec[field]); len(source) > 0 {
				selected := asString(source, "namespace")
				if selected != "" && selected != namespace {
					return errors.New("cross-namespace PVC data sources are denied")
				}
			}
		}
	}
	podSpec := object(obj["spec"])
	if kind == "CronJob" {
		podSpec = object(object(object(object(podSpec["jobTemplate"])["spec"])["template"])["spec"])
	} else if kind == "Deployment" || kind == "StatefulSet" || kind == "DaemonSet" || kind == "Job" {
		podSpec = object(object(podSpec["template"])["spec"])
	}
	for _, field := range []string{"hostNetwork", "hostPID", "hostIPC"} {
		if podSpec[field] == true {
			return errors.New("host namespaces are denied")
		}
	}
	for _, raw := range slice(podSpec["volumes"]) {
		if err := validateTenantVolume(object(raw)); err != nil {
			return err
		}
	}
	containers := append(slice(podSpec["containers"]), slice(podSpec["initContainers"])...)
	for _, raw := range containers {
		container := object(raw)
		security := object(container["securityContext"])
		if security["privileged"] == true || security["allowPrivilegeEscalation"] == true {
			return errors.New("privileged containers are denied")
		}
		for _, entry := range slice(container["ports"]) {
			if port := object(entry)["hostPort"]; port != nil && port != float64(0) && port != 0 {
				return errors.New("hostPort bypasses the shared PublicEdge service")
			}
		}
	}
	return nil
}

func validateTenantVolume(volume map[string]any) error {
	if !validKubernetesName(asString(volume, "name")) {
		return errors.New("workload volume requires a valid name")
	}
	allowed := map[string]bool{"emptyDir": true, "configMap": true, "secret": true, "persistentVolumeClaim": true, "downwardAPI": true, "projected": true}
	source := ""
	for key := range volume {
		if key == "name" {
			continue
		}
		if !allowed[key] || source != "" {
			return errors.New("workload volumes must use one tenant-local source: emptyDir, ConfigMap, Secret, PVC, downwardAPI, or projected")
		}
		source = key
	}
	if source == "" {
		return errors.New("workload volume source is required")
	}
	if source == "persistentVolumeClaim" && !validKubernetesName(asString(object(volume[source]), "claimName")) {
		return errors.New("workload PVC volume requires a tenant-local claim name")
	}
	if source == "configMap" && !validKubernetesName(asString(object(volume[source]), "name")) {
		return errors.New("workload ConfigMap or Secret volume requires a tenant-local name")
	}
	if source == "secret" && !validKubernetesName(asString(object(volume[source]), "secretName")) {
		return errors.New("workload ConfigMap or Secret volume requires a tenant-local name")
	}
	if source == "projected" {
		for _, raw := range slice(object(volume[source])["sources"]) {
			item := object(raw)
			if len(item) != 1 {
				return errors.New("projected volume sources must be explicit")
			}
			for key, value := range item {
				switch key {
				case "configMap", "secret":
					if !validKubernetesName(asString(object(value), "name")) {
						return errors.New("projected volume source requires a tenant-local name")
					}
				case "downwardAPI", "serviceAccountToken":
				default:
					return errors.New("projected volume source is not allowed")
				}
			}
		}
	}
	return nil
}

func validateTenantRoleRules(role map[string]any) error {
	allowed := map[string]map[string]bool{
		"": {"pods": true, "pods/log": true, "events": true, "configmaps": true, "services": true,
			"endpoints": true, "persistentvolumeclaims": true, "serviceaccounts": true},
		"apps":        {"deployments": true, "statefulsets": true, "daemonsets": true, "replicasets": true},
		"batch":       {"jobs": true, "cronjobs": true},
		"autoscaling": {"horizontalpodautoscalers": true},
		"policy":      {"poddisruptionbudgets": true},
	}
	// Workloads must use the validated MCP path for mutations. Granting a pod
	// create/patch permissions would bypass its hostPath and privilege checks.
	verbs := map[string]bool{"get": true, "list": true, "watch": true}
	rules := slice(role["rules"])
	if len(rules) == 0 || len(rules) > 32 {
		return errors.New("tenant Role requires between 1 and 32 bounded rules")
	}
	for _, raw := range rules {
		rule := object(raw)
		if len(rule) == 0 || rule["nonResourceURLs"] != nil {
			return errors.New("tenant Role cannot grant non-resource access")
		}
		groups, resources, actions := slice(rule["apiGroups"]), slice(rule["resources"]), slice(rule["verbs"])
		if len(groups) != 1 || len(resources) == 0 || len(resources) > 32 || len(actions) == 0 || len(actions) > 3 {
			return errors.New("tenant Role requires explicit API group, resources, and verbs")
		}
		group, ok := groups[0].(string)
		if !ok || allowed[group] == nil {
			return errors.New("tenant Role API group is not allowed")
		}
		for _, resource := range resources {
			name, ok := resource.(string)
			if !ok || !allowed[group][name] {
				return errors.New("tenant Role resource is not allowed")
			}
		}
		for _, action := range actions {
			name, ok := action.(string)
			if !ok || !verbs[name] {
				return errors.New("tenant Role verb is not allowed")
			}
		}
	}
	return nil
}

func validateTenantRoleBindingTarget(ctx context.Context, namespace string, binding map[string]any) error {
	name := asString(object(binding["roleRef"]), "name")
	path := "/apis/rbac.authorization.k8s.io/v1/namespaces/" + url.PathEscape(namespace) + "/roles/" + url.PathEscape(name)
	role, err := kubeRequest(ctx, http.MethodGet, path, nil)
	if err != nil {
		return errors.New("tenant RoleBinding target Role is unavailable or cannot be verified")
	}
	return validateTenantRoleRules(role)
}

func labelTenantObject(obj map[string]any, tenant, namespace string) (map[string]any, error) {
	raw, err := json.Marshal(obj)
	if err != nil {
		return nil, err
	}
	var value map[string]any
	if err = json.Unmarshal(raw, &value); err != nil {
		return nil, err
	}
	kind := asString(value, "kind")
	if kind != "PersistentVolumeClaim" && kind != "Deployment" && kind != "StatefulSet" && kind != "DaemonSet" && kind != "Job" && kind != "CronJob" {
		return value, nil
	}
	metadata := object(value["metadata"])
	name := asString(metadata, "name")
	if name == "" {
		return nil, errors.New("metered native resources require metadata.name")
	}
	hash := sha256Hex(tenant + "/" + namespace + "/" + kind + "/" + name)[:32]
	labels := map[string]any{"tenant": tenant, "resource_ref": hash, "tenancy.re8ch.com/tenant": tenant, "birfucate.re8ch.com/metered": "true"}
	metaLabels := object(metadata["labels"])
	for key, item := range labels {
		metaLabels[key] = item
	}
	metadata["labels"] = metaLabels
	value["metadata"] = metadata
	if kind != "PersistentVolumeClaim" {
		spec := object(value["spec"])
		if kind == "CronJob" {
			jobTemplate := object(spec["jobTemplate"])
			jobSpec := object(jobTemplate["spec"])
			template := object(jobSpec["template"])
			templateMeta := object(template["metadata"])
			templateLabels := object(templateMeta["labels"])
			for key, item := range labels {
				templateLabels[key] = item
			}
			templateMeta["labels"] = templateLabels
			template["metadata"] = templateMeta
			jobSpec["template"] = template
			jobTemplate["spec"] = jobSpec
			spec["jobTemplate"] = jobTemplate
		} else {
			template := object(spec["template"])
			templateMeta := object(template["metadata"])
			templateLabels := object(templateMeta["labels"])
			for key, item := range labels {
				templateLabels[key] = item
			}
			templateMeta["labels"] = templateLabels
			template["metadata"] = templateMeta
			spec["template"] = template
		}
		value["spec"] = spec
	}
	return value, nil
}

func (s *server) callKubernetes(ctx context.Context, id identity, name string, args map[string]any) (any, error) {
	if name != "tenant_kubernetes_get" {
		if err := requireOperator(id); err != nil {
			return nil, err
		}
	}
	namespace := asString(args, "namespace")
	if namespace == "" {
		namespace = id.DefaultNamespace
	}
	if !validKubernetesName(namespace) {
		return nil, errors.New("invalid Kubernetes name")
	}
	if err := readyNamespace(ctx, id.Tenant, namespace); err != nil {
		return nil, err
	}
	if name == "tenant_kubernetes_get" {
		kind := strings.ToLower(asString(args, "kind"))
		if kind == "databasecredential" {
			return s.databaseBindings(ctx, id, namespace, asString(args, "name"))
		}
		if !tenantReadKinds[kind] {
			return nil, errors.New("kind is not in the non-secret tenant read allowlist")
		}
		argv := []string{"kubectl", "--namespace", namespace, "get", kind}
		if target := asString(args, "name"); target != "" {
			if !validKubernetesName(target) {
				return nil, errors.New("invalid Kubernetes name")
			}
			argv = append(argv, target)
		}
		argv = append(argv, "-o", "json")
		result := commandResult(ctx, argv, nil, 120)
		result["tenantRef"], result["namespace"], result["role"] = id.Tenant, namespace, id.Role
		return result, nil
	}
	if name == "tenant_kubernetes_apply" {
		obj := object(args["object"])
		if !tenantApplyKinds[asString(obj, "apiVersion")+"/"+asString(obj, "kind")] {
			return nil, errors.New("object kind is not in the tenant workload allowlist")
		}
		if err := validateTenantObject(obj, namespace); err != nil {
			return nil, err
		}
		// Native PVCs consume the same storage entitlement as managed volume
		// claims. Check even on preview so discovery and execution agree.
		if asString(obj, "kind") == "PersistentVolumeClaim" {
			if err := requireGrantedConsumable(ctx, id, "storage.volume.v1"); err != nil {
				return nil, err
			}
		}
		if asString(obj, "kind") == "RoleBinding" {
			if err := validateTenantRoleBindingTarget(ctx, namespace, obj); err != nil {
				return nil, err
			}
		}
		metadata := object(obj["metadata"])
		metadata["namespace"] = namespace
		obj["metadata"] = metadata
		labeled, err := labelTenantObject(obj, id.Tenant, namespace)
		if err != nil {
			return nil, err
		}
		var config map[string]any
		if inputs, present := args["external_inputs"]; present {
			if !flag(args, "apply", false) {
				plan, err := (inputClient{}).project(ctx, id.Tenant, namespace, labeled, inputs)
				if err != nil {
					return nil, err
				}
				return map[string]any{"tenantRef": id.Tenant, "namespace": namespace, "role": id.Role, "applied": false, "object": labeled, "inputPlan": plan}, nil
			}
			client, err := newInputClient()
			if err != nil {
				return nil, err
			}
			config, err = client.project(ctx, id.Tenant, namespace, labeled, inputs)
			if err != nil {
				return nil, err
			}
			if err = validateTenantObject(labeled, namespace); err != nil {
				return nil, err
			}
		}
		preview := map[string]any{"tenantRef": id.Tenant, "namespace": namespace, "role": id.Role, "applied": false, "object": labeled}
		if !flag(args, "apply", false) {
			return preview, nil
		}
		if config != nil {
			// Reuse the same tenant-scoped SSA and namespace checks. Don't echo file bytes.
			if _, err := s.callKubernetes(ctx, id, name, map[string]any{"object": config, "namespace": namespace, "apply": true}); err != nil {
				return nil, errInputs
			}
		}
		serialized, _ := json.Marshal(labeled)
		result := commandResult(ctx, []string{"kubectl", "--namespace", namespace, "apply", "--server-side", "--field-manager=re8ch-tenant-api", "-f", "-", "-o", "json"}, ptr(string(serialized)), 180)
		if result["exit_code"] != 0 {
			return nil, errors.New(asString(result, "stderr"))
		}
		preview["applied"], preview["result"] = true, result
		return preview, nil
	}
	kind := strings.ToLower(asString(args, "kind"))
	if !tenantMutableKind(kind) {
		return nil, errors.New("kind is not in the tenant workload allowlist")
	}
	target := asString(args, "name")
	if !validKubernetesName(target) {
		return nil, errors.New("invalid Kubernetes name")
	}
	preview := map[string]any{"tenantRef": id.Tenant, "namespace": namespace, "role": id.Role, "deleted": false, "kind": kind, "name": target}
	if !flag(args, "apply", false) {
		return preview, nil
	}
	result := commandResult(ctx, []string{"kubectl", "--namespace", namespace, "delete", kind, target, "-o", "name"}, nil, 120)
	if result["exit_code"] != 0 {
		return nil, errors.New(asString(result, "stderr"))
	}
	preview["deleted"], preview["result"] = true, result
	return preview, nil
}

func ptr(value string) *string { return &value }

func sha256Hex(value string) string {
	digest := sha256.Sum256([]byte(value))
	return hex.EncodeToString(digest[:])
}
