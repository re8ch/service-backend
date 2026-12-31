package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"time"
)

// Only the Catalog BFF may reach this private listener. Catalog checks project
// grants. The executor separately resolves caller membership on every call.
func executorMux() http.Handler {
	mux := http.NewServeMux()
	for _, route := range []string{"GET /readyz", "GET /livez"} {
		mux.HandleFunc(route, func(w http.ResponseWriter, r *http.Request) { writeJSON(w, 200, map[string]bool{"ready": true}) })
	}
	mux.HandleFunc("POST /mcp", (&server{}).executorRPC)
	return mux
}

const sharedDatabaseClass = "database.postgresql.shared.v1"

func executorDatabaseName(ref string) string {
	digest := sha256.Sum256([]byte(ref))
	return fmt.Sprintf("db-%x", digest[:16])
}

func executorDatabaseRequest(name any, ref string, spec map[string]any) bool {
	params := object(spec["parameters"])
	size, ok := params["storageGiB"].(float64)
	return name == executorDatabaseName(ref) && len(spec) == 3 && spec["serviceClass"] == sharedDatabaseClass && spec["planRef"] == "standard" && len(params) == 1 && ok && size >= 1 && size <= 1024 && float64(int(size)) == size
}

func (s *server) executorRPC(w http.ResponseWriter, r *http.Request) {
	var request struct {
		JSONRPC string
		ID      int
		Method  string
		Params  struct {
			Name      string
			Arguments map[string]any
		}
	}
	dec := json.NewDecoder(http.MaxBytesReader(w, r.Body, 1<<20))
	if dec.Decode(&request) != nil || dec.Decode(new(any)) != io.EOF || request.JSONRPC != "2.0" || request.ID != 1 || request.Method != "tools/call" || request.Params.Arguments == nil {
		w.WriteHeader(400)
		return
	}
	tenant := r.Header.Get("X-RE8CH-Tenant")
	token, ok := strings.CutPrefix(r.Header.Get("Authorization"), "Bearer ")
	if !ok || token == "" {
		w.WriteHeader(401)
		return
	}
	if !tenantName.MatchString(tenant) || tenant == "admin" || tenant == "personal-standard" {
		w.WriteHeader(403)
		return
	}
	ctx, cancel := context.WithTimeout(r.Context(), 85*time.Second)
	defer cancel()
	id, err := s.verifySupabase(ctx, token)
	if err != nil {
		if errors.Is(err, errIdentityUnavailable) {
			w.WriteHeader(503)
		} else {
			w.WriteHeader(401)
		}
		return
	}
	membership, err := controlRequestBody(ctx, tenant, "/v1/resolve-supabase", map[string]string{"tenantRef": tenant, "accessToken": token})
	if err != nil || !executorMembership(&id, tenant, membership) {
		w.WriteHeader(403)
		return
	}
	result, err := s.executorCall(ctx, id, r.Header.Get("X-Catalog-Service-Ref"), request.Params.Name, request.Params.Arguments)
	if err != nil {
		w.WriteHeader(422)
		return
	}
	writeJSON(w, 200, map[string]any{"jsonrpc": "2.0", "id": 1, "result": map[string]any{"structuredContent": result}})
}

func executorMembership(id *identity, tenant string, row map[string]any) bool {
	role := asString(row, "role")
	ns := asString(row, "defaultNamespace")
	runtime := asString(row, "runtimeTenantRef")
	if runtime == "" {
		runtime = tenant
	}
	if id.Subject == "" || row["tenantRef"] != tenant || !validKubernetesName(ns) || (role != "operator" && role != "admin" && role != "viewer") || (runtime != tenant && (runtime != "personal-standard" || tenant != "personal-"+id.Subject)) {
		return false
	}
	id.Tenant, id.OrganizationRef, id.RuntimeTenantRef, id.DefaultNamespace, id.Role = tenant, tenant, runtime, ns, role
	id.NativeAccess = row["nativeAccess"] == true
	id.HostingMode = asString(row, "hostingMode")
	id.AccessStatus = "ready"
	return true
}

var executorRef = regexp.MustCompile(`^[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*$`)
var executorOperation = regexp.MustCompile(`^op_[a-f0-9]{32}$`)
var errExecutorScope = errors.New("operation outside Catalog service scope")

func (s *server) executorCall(ctx context.Context, id identity, ref, tool string, args map[string]any) (any, error) {
	tenant := id.Tenant
	switch tool {
	case "tenant_self_service_capabilities":
		ns, e := controlRequest(ctx, tenant, "/v1/namespaces")
		if e != nil {
			return nil, e
		}
		grants, e := tenantGrantedConsumables(ctx, tenant, id.Role)
		if e != nil {
			return nil, e
		}
		state := selfServiceCapabilitiesFromState(id, ns, grants)
		if e := publishPublicEndpointLimit(ctx, tenant, state); e != nil {
			return nil, e
		}
		return state, nil
	case "service_instance_list":
		rows, e := controlRequest(ctx, tenant, "/v1/services")
		if e != nil {
			return nil, e
		}
		instances := []any{}
		for _, item := range slice(rows["items"]) {
			spec := object(object(item)["spec"])
			if spec["tenantRef"] == tenant && spec["serviceClass"] == "registry.harbor.v1" {
				instances = append(instances, item)
			} else if spec["tenantRef"] == tenant && spec["serviceClass"] == sharedDatabaseClass && executorRef.MatchString(ref) && strings.HasPrefix(ref, tenant+"/") && requireOperator(id) == nil {
				meta := object(object(item)["metadata"])
				if meta["name"] != executorDatabaseName(ref) {
					continue
				}
				status := object(object(item)["status"])
				instances = append(instances, map[string]any{
					"metadata": map[string]any{"name": meta["name"], "generation": meta["generation"], "deletionTimestamp": meta["deletionTimestamp"]},
					"spec":     map[string]any{"tenantRef": tenant, "serviceClass": sharedDatabaseClass, "plan": spec["plan"], "lifecycle": spec["lifecycle"], "parameters": map[string]any{"storageGiB": object(spec["parameters"])["storageGiB"]}},
					"status":   map[string]any{"phase": status["phase"], "observedGeneration": status["observedGeneration"]},
				})
			}
		}
		return map[string]any{"tenantRef": tenant, "instances": instances}, nil
	}
	if !executorRef.MatchString(ref) || !strings.HasPrefix(ref, tenant+"/") || requireOperator(id) != nil {
		return nil, errExecutorScope
	}
	name := fmt.Sprintf("catalog-%x", sha256.Sum256([]byte(ref)))[:32]
	switch tool {
	case "tenant_desktop_vm":
		if tenant != "re8ch" || !id.NativeAccess || !desktopArgs(args, ref, name) {
			return nil, errExecutorScope
		}
		if err := readyNamespace(ctx, tenant, desktopNS); err != nil {
			return nil, err
		}
		return desktopLifecycle(ctx, kubeRequest, ref, name, args)
	case "service_database_query":
		if err := requireGrantedConsumable(ctx, id, sharedDatabaseClass); err != nil {
			return nil, err
		}
		query, ok := args["query"].(string)
		if !ok || len(args) != 1 || len(query) == 0 || len(query) > 16384 {
			return nil, errExecutorScope
		}
		token, err := os.ReadFile("/var/run/secrets/biziops-postgresql-provider/token")
		if err != nil {
			return nil, errExecutorScope
		}
		payload, err := json.Marshal(map[string]string{"tenantRef": tenant, "serviceRef": ref, "query": query})
		if err != nil {
			return nil, errExecutorScope
		}
		req, err := http.NewRequestWithContext(ctx, "POST", "http://postgresql-provider.tenant-infrastructure.svc:8080/v1/query", bytes.NewReader(payload))
		if err != nil {
			return nil, errExecutorScope
		}
		req.Header.Set("Content-Type", "application/json")
		req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(token)))
		client := http.Client{Timeout: 25 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
		res, err := client.Do(req)
		if err != nil {
			return nil, errExecutorScope
		}
		defer res.Body.Close()
		var result map[string]any
		if res.StatusCode != http.StatusOK || json.NewDecoder(io.LimitReader(res.Body, 262145)).Decode(&result) != nil {
			return nil, errExecutorScope
		}
		return result, nil
	case "runtime_image_build":
		if args["action"] == "get" && executorOperation.MatchString(asString(args, "operation_id")) {
			return s.callBuild(ctx, tenant, "harbor_build_get", args)
		}
	case "tenant_namespace_create":
		if id.NativeAccess && args["namespace"] == id.DefaultNamespace {
			return s.callNamespace(ctx, id, tool, args)
		}
	case "service_instance_plan", "service_instance_create":
		spec := object(args["spec"])
		harbor := spec["serviceClass"] == "registry.harbor.v1" && spec["planRef"] == "build-push" && args["name"] == tenant+"-build"
		if harbor || executorDatabaseRequest(args["name"], ref, spec) {
			if err := requireGrantedConsumable(ctx, id, asString(spec, "serviceClass")); err != nil {
				return nil, err
			}
			payload := map[string]any{"name": args["name"], "spec": spec}
			path := "/v1/services/plan"
			if tool == "service_instance_create" {
				path = "/v1/services"
				payload["idempotencyKey"] = args["idempotency_key"]
			}
			return controlRequestBody(ctx, tenant, path, payload)
		}
	case "service_binding_create":
		resource := asString(args, "resource_ref")
		candidate, err := resourceName(tenant, resource)
		if err == nil && validKubernetesName(candidate) && id.NativeAccess {
			row, e := controlRequest(ctx, tenant, "/v1/services/"+url.PathEscape(candidate))
			if e != nil {
				return nil, e
			}
			return executorBinding(id, args, row)
		}
	case "tenant_exposure_create", "tenant_exposure_get", "tenant_exposure_delete":
		namespace := id.DefaultNamespace
		if !id.NativeAccess || namespace == "" || args["namespace"] != namespace || args["name"] != name {
			return nil, errExecutorScope
		}
		if tool == "tenant_exposure_get" {
			return s.readExposures(ctx, id, exposureReadInput{Namespace: namespace, Name: name})
		}
		if args["apply"] != true {
			return nil, errExecutorScope
		}
		if tool == "tenant_exposure_delete" {
			return s.deleteExposure(ctx, id, exposureDeleteInput{Namespace: namespace, Name: name, Apply: true})
		}
		if args["service"] != name || args["port"] != float64(80) || (args["path"] != nil && args["path"] != "/") {
			return nil, errExecutorScope
		}
		service, e := commandJSON(ctx, []string{"kubectl", "--namespace", namespace, "get", "service", name, "-o", "json"})
		if e != nil {
			return nil, e
		}
		if !catalogExposureService(service, ref, name) {
			return nil, errExecutorScope
		}
		result, e := s.createExposure(ctx, id, exposureCreateInput{Namespace: namespace, Name: name, Service: name, Port: 80, Path: "/", Apply: true})
		if e != nil {
			return nil, e
		}
		return result, nil
	case "tenant_workload_diagnostics":
		if id.NativeAccess && id.DefaultNamespace != "" && args["namespace"] == id.DefaultNamespace && args["name"] == name {
			return workloadDiagnostics(ctx, id.DefaultNamespace, name, ref)
		}
	case "tenant_kubernetes_get":
		if id.NativeAccess && args["name"] == name && (args["kind"] == "deployment" || args["kind"] == "service") {
			return s.callKubernetes(ctx, id, tool, args)
		}
	case "tenant_kubernetes_apply":
		obj := object(args["object"])
		meta := object(obj["metadata"])
		if id.NativeAccess && meta["name"] == name && meta["namespace"] == args["namespace"] && object(meta["annotations"])["catalog.re8ch.com/service"] == ref && (obj["kind"] == "Deployment" || obj["kind"] == "Service") {
			return s.callKubernetes(ctx, id, tool, args)
		}
	case "tenant_claim_get":
		if args["name"] == name {
			return s.callClaim(ctx, id, tool, args)
		}
	case "tenant_claim_create", "tenant_claim_update", "tenant_claim_plan":
		claim := object(args["claim"])
		spec := object(claim["spec"])
		if object(claim["metadata"])["name"] == name && spec["tenantRef"] == tenant && spec["capability"] == "compute.workload.v1" && object(object(spec["parameters"])["env"])["CATALOG_SERVICE_REF"] == ref && (tool != "tenant_claim_update" || args["name"] == name) {
			return s.callClaim(ctx, id, tool, args)
		}
	}
	return nil, errExecutorScope
}

// The Harbor provider owns projection. No Secret permission is needed here.
func executorBinding(id identity, args, row map[string]any) (any, error) {
	const kind = "kubernetes:image-pull-secret"
	const secret = "catalog-registry-pull"
	meta, spec, status := object(row["metadata"]), object(row["spec"]), object(row["status"])
	access := object(status["access"])
	params := object(args["parameters"])
	ref := "service://" + id.Tenant + "/" + asString(meta, "name")
	generation, _ := meta["generation"].(float64)
	if args["resource_ref"] != ref || args["binding_type"] != kind || params["namespace"] != id.DefaultNamespace || params["secretName"] != secret ||
		spec["tenantRef"] != id.Tenant || spec["serviceClass"] != "registry.harbor.v1" || spec["plan"] != "build-push" || spec["lifecycle"] != "Requested" ||
		meta["deletionTimestamp"] != nil || generation <= 0 || status["observedGeneration"] != generation || status["phase"] != "Ready" ||
		asString(access, "project") == "" || object(spec["parameters"])["project"] != access["project"] || access["pullCredentialVerified"] != true ||
		access["pullSecretName"] != secret || access["pullSecretNamespace"] != id.DefaultNamespace {
		return nil, errExecutorScope
	}
	return map[string]any{"state": "Ready", "resourceRef": ref, "bindingType": kind, "namespace": id.DefaultNamespace, "secretName": secret, "credentialMaterialReturned": false}, nil
}

// The edge policy selects this single Catalog workload on its named HTTP port.
func catalogExposureService(service map[string]any, ref, name string) bool {
	spec := object(service["spec"])
	selector := object(spec["selector"])
	if object(object(service["metadata"])["annotations"])["catalog.re8ch.com/service"] != ref ||
		len(selector) != 1 || selector["app.kubernetes.io/name"] != name || validateExposureServiceSpec(spec, 80) != nil {
		return false
	}
	for _, p := range slice(spec["ports"]) {
		port := object(p)
		if exposureIntValue(port["port"]) == 80 && port["targetPort"] == "http" {
			return true
		}
	}
	return false
}
