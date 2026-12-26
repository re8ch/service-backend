package main

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"net/url"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

var providerBacked = map[string]bool{
	"network.among-clusters.v1": true, "database.postgresql.shared.v1": true,
	"registry.harbor.v1": true, "registry.oci.harbor.v1": true,
	"observability.grafana.v1": true, "observability.stack.v1": true,
	"integration.mcp.managed.v1": true, "integration.mcp.byoc.v1": true,
	"integration.oauth.application.v1": true,
	"application.ledger.v1":            true, "integration.github.enterprise-governance.v1": true,
	"infrastructure.ssh-broker.v1": true,
	"ai.model-gateway.v1":          true, "collaboration.stalwart.v1": true,
	"sandbox.runtime.v1": true,
}

func liveServiceOnly(services []map[string]any, tenant string) []map[string]any {
	filtered := []map[string]any{}
	for _, service := range services {
		serviceClass := asString(service, "serviceClass")
		if providerBacked[serviceClass] && (serviceClass != "network.among-clusters.v1" || tenant == "artchais") &&
			(serviceClass != "integration.github.enterprise-governance.v1" || tenant == "admin") &&
			(serviceClass != "infrastructure.ssh-broker.v1" || tenant == "admin") {
			filtered = append(filtered, service)
		}
	}
	return filtered
}

func activeGrantedServices(services []map[string]any, grants []map[string]any) []map[string]any {
	active := map[string]bool{}
	for _, grant := range grants {
		if asString(grant, "lifecycle") == "Active" {
			active[asString(grant, "consumableRef")] = true
		}
	}
	filtered := []map[string]any{}
	for _, service := range services {
		if active[asString(service, "serviceClass")] {
			filtered = append(filtered, service)
		}
	}
	return filtered
}

func noLiveServiceProvisioner(serviceClass string) error {
	if serviceClass == "storage.volume.v1" || serviceClass == "compute.workload.v1" {
		return errors.New("service class has no live service-instance provisioner; use tenant_claim_plan and tenant_claim_create for this capability")
	}
	return errors.New("service class has no live provisioner; discover currently executable operations with tenant_self_service_capabilities")
}

func legacyIntentOnly(item map[string]any) map[string]any {
	copy := make(map[string]any, len(item)+2)
	for key, value := range item {
		copy[key] = value
	}
	copy["fulfillmentState"] = "legacy-intent-only"
	copy["provisioned"] = false
	return copy
}

func slice(value any) []any { result, _ := value.([]any); return result }

// Older controllers omit consumable; their Ready observation is accepted only
// for the current desired lifecycle and generation. Explicit invalidation wins.
func sandboxAccessReady(instance map[string]any) bool {
	meta, spec, status := object(instance["metadata"]), object(instance["spec"]), object(instance["status"])
	access := object(status["access"])
	if spec["lifecycle"] != "Requested" || status["phase"] != "Ready" || access["consumable"] == false {
		return false
	}
	number := func(v any) (float64, bool) {
		var n float64
		switch v := v.(type) {
		case float64:
			n = v
		case int:
			n = float64(v)
		case int64:
			n = float64(v)
		default:
			return 0, false
		}
		return n, n > 0 && n <= 1<<53 && n == float64(int64(n))
	}
	wanted, validWanted := number(meta["generation"])
	observed, validObserved := number(status["observedGeneration"])
	if !validWanted || !validObserved || wanted != observed {
		return false
	}
	state := strings.ToLower(asString(access, "providerState"))
	return state == "" || state == "running" || state == "ready"
}

func providerBindings(instances []any, tenant, ref string) []map[string]any {
	bindings := []map[string]any{}
	for _, raw := range instances {
		instance := object(raw)
		meta, spec, status := object(instance["metadata"]), object(instance["spec"]), object(instance["status"])
		name, uid := asString(meta, "name"), asString(meta, "uid")
		serviceClass := asString(spec, "serviceClass")
		resourceRef := "service://" + tenant + "/" + name
		if serviceClass == "ai.model-gateway.v1" || serviceClass == "collaboration.stalwart.v1" || serviceClass == "sandbox.runtime.v1" {
			accessRef := asString(object(status["access"]), "accessRef")
			validAccess := (serviceClass == "ai.model-gateway.v1" && strings.HasPrefix(accessRef, "credential://litellm/"+tenant+"/")) ||
				(serviceClass == "collaboration.stalwart.v1" && strings.HasPrefix(accessRef, "account://stalwart/"+tenant+"/")) ||
				(serviceClass == "sandbox.runtime.v1" && strings.HasPrefix(accessRef, "capability://cubesandbox/"+tenant+"/"))
			if serviceClass == "sandbox.runtime.v1" && !sandboxAccessReady(instance) {
				continue
			}
			validPhase := status["phase"] == "Ready" ||
				(serviceClass == "collaboration.stalwart.v1" && status["phase"] == "AuthorizationRequired")
			if asString(spec, "tenantRef") == tenant && name != "" && uid != "" && validPhase &&
				(ref == "" || ref == resourceRef) && validAccess {
				state := "Ready"
				if status["phase"] == "AuthorizationRequired" {
					state = "AuthorizationRequired"
				}
				binding := map[string]any{
					"bindingRef": "binding://" + tenant + "/provider/" + uid, "resourceRef": resourceRef,
					"bindingType": "access:broker-reference", "accessRef": accessRef, "serviceClass": serviceClass,
					"source": "provider-status", "state": state, "revocable": false,
					"revokeWith": "service_instance_suspend", "credentialMaterialReturned": false,
				}
				if conn, ok := object(status["access"])["callerConnection"]; ok && serviceClass == "collaboration.stalwart.v1" {
					binding["callerConnection"] = conn
				}
				bindings = append(bindings, binding)
			}
			continue
		}
		if serviceClass == oauthInstanceClass {
			binding, client, err := oauthInstanceBinding(tenant, resourceRef, instance)
			if err == nil && (ref == "" || ref == resourceRef) {
				bindings = append(bindings, map[string]any{"bindingRef": binding, "resourceRef": resourceRef,
					"bindingType": "oauth:client-reference", "clientRef": client, "serviceClass": serviceClass,
					"source": "provider-status", "state": "Ready", "revocable": false,
					"revokeWith": "service_instance_suspend", "credentialMaterialReturned": false})
			}
			continue
		}
		if serviceClass == "integration.github.enterprise-governance.v1" {
			accessRef := asString(object(status["access"]), "accessRef")
			if tenant == "admin" && asString(spec, "tenantRef") == tenant && name == "github-enterprise-governance" && uid != "" &&
				status["phase"] == "Ready" && (ref == "" || ref == resourceRef) && accessRef == "capability://github-enterprise-governance/admin/default" {
				bindings = append(bindings, map[string]any{
					"bindingRef": "binding://" + tenant + "/provider/" + uid, "resourceRef": resourceRef,
					"bindingType": "access:broker-reference", "accessRef": accessRef, "serviceClass": serviceClass,
					"source": "provider-status", "state": "Ready", "revocable": false,
					"revokeWith": "service_instance_suspend", "credentialMaterialReturned": false,
				})
			}
			continue
		}
		if serviceClass == "infrastructure.ssh-broker.v1" {
			accessRef := asString(object(status["access"]), "accessRef")
			if tenant == "admin" && asString(spec, "tenantRef") == tenant && name == "ssh-broker" && uid != "" &&
				status["phase"] == "Ready" && (ref == "" || ref == resourceRef) && accessRef == "capability://ssh-broker/admin/default" {
				bindings = append(bindings, map[string]any{
					"bindingRef": "binding://" + tenant + "/provider/" + uid, "resourceRef": resourceRef,
					"bindingType": "access:broker-reference", "accessRef": accessRef, "serviceClass": serviceClass,
					"source": "provider-status", "state": "Ready", "revocable": false,
					"revokeWith": "service_instance_suspend", "credentialMaterialReturned": false,
				})
			}
			continue
		}
		if serviceClass == "application.ledger.v1" {
			access := object(status["access"])
			endpointRef := asString(access, "endpointRef")
			if asString(spec, "tenantRef") == tenant && name != "" && uid != "" && status["phase"] == "Ready" &&
				(ref == "" || ref == resourceRef) && strings.HasPrefix(endpointRef, "https://") {
				bindings = append(bindings, map[string]any{
					"bindingRef": "binding://" + tenant + "/provider/" + uid, "resourceRef": resourceRef,
					"bindingType": "endpoint:oauth", "endpointRef": endpointRef, "serviceClass": serviceClass,
					"source": "provider-status", "state": "Ready", "revocable": false,
					"revokeWith": "service_instance_suspend", "credentialMaterialReturned": false,
				})
			}
			continue
		}
		if serviceClass == "database.postgresql.shared.v1" {
			accessRef := asString(object(status["access"]), "accessRef")
			validAccess := strings.HasPrefix(accessRef, "credential://postgresql/"+tenant+"/") ||
				(tenant == "re8ch" && name == "pg-re8ch" && accessRef == "capability://supabase-mcp/re8ch/pg-re8ch") ||
				(tenant == "admin" && name == "pg-identity" && accessRef == "capability://supabase-mcp/admin/pg-identity") ||
				(tenant == "admin" && name == "pg-billing" && accessRef == "capability://supabase-mcp/admin/pg-billing")
			if asString(spec, "tenantRef") == tenant && uid != "" && status["phase"] == "Ready" &&
				(ref == "" || ref == resourceRef) && validAccess {
				bindings = append(bindings, map[string]any{
					"bindingRef": "binding://" + tenant + "/provider/" + uid, "resourceRef": resourceRef,
					"bindingType": "access:broker-reference", "accessRef": accessRef, "serviceClass": serviceClass,
					"source": "provider-status", "state": "Ready", "revocable": false,
					"revokeWith": "service_instance_suspend", "credentialMaterialReturned": false,
				})
			}
			continue
		}
		credentialRef := asString(status, "humanCredentialRef")
		// Machine Harbor plans publish their broker reference under status.access,
		// not status.humanCredentialRef. Prefer that reference so callers do not
		// create a generic access:// binding that runtime-image tools cannot use.
		if serviceClass == "registry.harbor.v1" {
			credentialRef = asString(object(status["access"]), "robotCredentialRef")
			if credentialRef == "" {
				credentialRef = asString(status, "humanCredentialRef")
			}
		}
		provider := map[string]string{"registry.harbor.v1": "harbor", "observability.grafana.v1": "grafana"}[serviceClass]
		if asString(spec, "tenantRef") != tenant || provider == "" || name == "" || uid == "" ||
			status["phase"] != "Ready" || (ref != "" && ref != resourceRef) ||
			!strings.HasPrefix(credentialRef, "credential://"+provider+"/"+tenant+"/") {
			continue
		}
		if generation, ok := meta["generation"]; ok && status["observedGeneration"] != generation {
			continue
		}
		bindings = append(bindings, map[string]any{
			"bindingRef":                 "binding://" + tenant + "/provider/" + uid,
			"resourceRef":                resourceRef,
			"bindingType":                "access:broker-reference",
			"accessRef":                  credentialRef,
			"serviceClass":               serviceClass,
			"source":                     "provider-status",
			"state":                      "Ready",
			"revocable":                  false,
			"revokeWith":                 "service_instance_suspend",
			"credentialMaterialReturned": false,
		})
		webIdentity := object(object(status["access"])["webIdentity"])
		subjectRef, issuer := asString(webIdentity, "subjectRef"), asString(webIdentity, "issuer")
		if issuer == "https://db-rw.re8ch.com/auth/v1" &&
			strings.HasPrefix(subjectRef, "identity://pg-identity/") &&
			len(strings.TrimPrefix(subjectRef, "identity://pg-identity/")) == 36 {
			bindings = append(bindings, map[string]any{
				"bindingRef":  "binding://" + tenant + "/provider/" + uid + "/oauth-web",
				"resourceRef": resourceRef, "bindingType": "identity:oauth-web",
				"identityRef": subjectRef, "issuer": issuer, "serviceClass": serviceClass,
				"source": "provider-status", "state": "Declared", "runtimeVerified": false, "revocable": false,
				"revokeWith": "service_instance_suspend", "credentialMaterialReturned": false,
			})
		}
	}
	return bindings
}

func (s *server) serviceBindings(ctx context.Context, id identity, ref string) ([]map[string]any, error) {
	tenant := id.Tenant
	items, err := s.bindingList(tenant, ref)
	if err != nil {
		return nil, err
	}
	controlled, err := controlRequest(ctx, tenant, "/v1/services")
	if err != nil {
		return nil, err
	}
	s.projectMailboxConnections(ctx, id, slice(controlled["items"]))
	return append(items, providerBindings(slice(controlled["items"]), tenant, ref)...), nil
}

func requireOperator(id identity) error {
	if id.Role != "operator" && id.Role != "admin" {
		return errors.New("an operator tenant role is required")
	}
	return nil
}

func normalizedServiceSpec(value map[string]any) (map[string]any, error) {
	spec := make(map[string]any, len(value)+1)
	for key, item := range value {
		spec[key] = item
	}
	plan := asString(spec, "plan")
	if plan == "" {
		return spec, nil
	}
	if planRef := asString(spec, "planRef"); planRef != "" && planRef != plan {
		return nil, errors.New("plan and planRef must match")
	}
	delete(spec, "plan")
	spec["planRef"] = plan
	return spec, nil
}

func harborPullRobotRef(tenant string, instance map[string]any) (string, error) {
	meta, spec, status := object(instance["metadata"]), object(instance["spec"]), object(instance["status"])
	access := object(status["access"])
	denied := errors.New("a current verified tenant Harbor pull robot is required")
	if spec["tenantRef"] != tenant || spec["serviceClass"] != "registry.harbor.v1" ||
		spec["lifecycle"] != "Requested" || meta["deletionTimestamp"] != nil ||
		status["phase"] != "Ready" || meta["generation"] == nil || status["observedGeneration"] != meta["generation"] ||
		asString(access, "project") == "" || access["project"] != object(spec["parameters"])["project"] {
		return "", denied
	}
	robot := asString(access, "robotCredentialRef")
	var ref string
	switch spec["plan"] {
	case "pull":
		if access["credentialVerified"] != true {
			return "", denied
		}
		ref = robot
	case "build-push":
		ref = asString(access, "pullRobotCredentialRef")
		if access["pullCredentialVerified"] != true || robot == "" || ref == robot {
			return "", denied
		}
	default:
		return "", denied
	}
	match := credentialRef.FindStringSubmatch(ref)
	if match == nil || match[1] != "harbor" || match[2] != tenant {
		return "", denied
	}
	return ref, nil
}

func projectHarborPullSecret(ctx context.Context, id identity, resourceRef string, instance, parameters map[string]any) (map[string]any, error) {
	if err := requireOperator(id); err != nil {
		return nil, err
	}
	if len(parameters) != 2 {
		return nil, errors.New("Harbor pull-secret binding requires namespace and secretName")
	}
	namespace, secretName := asString(parameters, "namespace"), asString(parameters, "secretName")
	if !validKubernetesName(namespace) || !validKubernetesName(secretName) {
		return nil, errors.New("Harbor pull-secret binding target is invalid")
	}
	if err := readyNamespace(ctx, id.Tenant, namespace); err != nil {
		return nil, err
	}
	meta := object(instance["metadata"])
	pullRef, err := harborPullRobotRef(id.Tenant, instance)
	if err != nil {
		return nil, err
	}
	provider, material, err := credentialMaterial(ctx, id.Tenant, pullRef)
	if err != nil || provider != "harbor" || material["project"] != asString(object(object(instance["status"])["access"]), "project") ||
		material["username"] == "" || material["password"] == "" {
		return nil, errors.New("Harbor pull robot credential is unavailable")
	}
	auth := base64.StdEncoding.EncodeToString([]byte(material["username"] + ":" + material["password"]))
	dockerconfig, err := json.Marshal(map[string]any{"auths": map[string]any{"registry.re8ch.com": map[string]any{
		"username": material["username"], "password": material["password"], "auth": auth,
	}}})
	if err != nil {
		return nil, err
	}
	manifest := map[string]any{"apiVersion": "v1", "kind": "Secret", "type": "kubernetes.io/dockerconfigjson",
		"metadata": map[string]any{"name": secretName, "namespace": namespace, "labels": map[string]any{
			"credentials.re8ch.com/provider": "harbor", "credentials.re8ch.com/tenant": id.Tenant,
			"credentials.re8ch.com/managed-by": "credential-broker",
		}}, "stringData": map[string]any{".dockerconfigjson": string(dockerconfig)}}
	exists := commandResult(ctx, []string{"kubectl", "--namespace", namespace, "get", "secret", secretName, "-o", "name"}, nil, 30)
	if exists["exit_code"] == 0 {
		cleaned := commandResult(ctx, []string{"kubectl", "--namespace", namespace, "annotate", "secret", secretName,
			"kubectl.kubernetes.io/last-applied-configuration-", "--overwrite"}, nil, 30)
		if cleaned["exit_code"] != 0 {
			return nil, errors.New("legacy docker credential annotation removal failed")
		}
	} else if !strings.Contains(asString(exists, "stderr"), "NotFound") {
		return nil, errors.New("docker credential target lookup failed")
	}
	serialized, _ := json.Marshal(manifest)
	applied := commandResult(ctx, []string{"kubectl", "--namespace", namespace, "apply", "--server-side",
		"--field-manager=credential-broker", "-f", "-", "-o", "name"}, ptr(string(serialized)), 120)
	if applied["exit_code"] != 0 {
		return nil, errors.New("docker credential injection failed")
	}
	uid := asString(meta, "uid")
	if uid == "" {
		uid = asString(meta, "name")
	}
	return map[string]any{"bindingRef": "binding://" + id.Tenant + "/provider/" + tokenDigest(uid + "/" + namespace + "/" + secretName)[:32],
		"resourceRef": resourceRef, "bindingType": "kubernetes:image-pull-secret", "namespace": namespace,
		"secretName": secretName, "state": "Ready", "source": "credential-broker", "credentialMaterialReturned": false}, nil
}

// Stalwart's default member workflow provisions the mailbox for the verified
// caller. Keep the subject server-owned so self-service clients do not need to
// discover, copy, or guess an identity UUID. Organization operators may still
// provide an explicit identityUserRef when provisioning another active member.
func bindStalwartSelfIdentity(id identity, spec map[string]any) (map[string]any, error) {
	if asString(spec, "serviceClass") != "collaboration.stalwart.v1" {
		return spec, nil
	}
	parameters := object(spec["parameters"])
	if asString(parameters, "identityUserRef") != "" {
		return spec, nil
	}
	if id.Subject == "" || id.Service {
		return nil, errors.New("an authenticated organization member is required for Stalwart self-service")
	}
	boundParameters := make(map[string]any, len(parameters)+1)
	for key, value := range parameters {
		boundParameters[key] = value
	}
	boundParameters["identityUserRef"] = id.Subject
	boundSpec := make(map[string]any, len(spec))
	for key, value := range spec {
		boundSpec[key] = value
	}
	boundSpec["parameters"] = boundParameters
	return boundSpec, nil
}

func (s *server) registerServiceTools(ms *mcp.Server) {
	s.registerSelectedServiceTools(ms, "service_catalog_list", "service_instance_plan", "service_instance_create", "service_instance_get", "service_instance_list", "service_instance_update", "service_instance_suspend", "service_instance_resume", "service_instance_delete", "service_binding_create", "service_binding_list", "service_binding_revoke", "usage_summary_get", "usage_events_list", "operation_get")
}

func (s *server) registerSelectedServiceTools(ms *mcp.Server, names ...string) {
	definitions, err := legacyDefinitions()
	if err != nil {
		panic(err)
	}
	for _, name := range names {
		definition := definitions[name]
		if definition.Name == "" {
			panic("missing tenant schema: " + name)
		}
		mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations(name), Name: name, Description: definition.Description, InputSchema: definition.InputSchema},
			func(ctx context.Context, _ *mcp.CallToolRequest, args map[string]any) (*mcp.CallToolResult, any, error) {
				id, err := identityFrom(ctx)
				if err != nil {
					return nil, nil, err
				}
				if name == "service_instance_list" || name == "service_binding_list" {
					if err := requireActiveOrganization(ctx, id); err != nil {
						return nil, nil, err
					}
				}
				value, err := s.callService(ctx, id, name, args)
				return nil, value, err
			})
	}
}

func fallbackControl(err error) bool {
	var failure controlHTTPError
	return errors.As(err, &failure) && failure.Status != 401 && failure.Status != 403
}

func (s *server) callService(ctx context.Context, id identity, name string, args map[string]any) (any, error) {
	tenant := id.Tenant
	ref := asString(args, "resource_ref")
	switch name {
	case "service_catalog_list":
		catalog, err := serviceCatalog()
		if err != nil {
			return nil, err
		}
		grants, err := tenantGrantedConsumables(ctx, tenant, id.Role)
		if err != nil {
			return nil, err
		}
		services := activeGrantedServices(liveServiceOnly(catalog, tenant), grants)
		managed, err := managedToolInstallations(ctx, tenant)
		if err != nil {
			return nil, err
		}
		for _, item := range managed {
			services = append(services, item.catalogProjection())
		}
		if tenant == "artchais" {
			if _, err = controlRequest(ctx, tenant, "/v1/services/catalog"); err != nil {
				var denied controlHTTPError
				if errors.As(err, &denied) && (denied.Status == 401 || denied.Status == 403) {
					filtered := []map[string]any{}
					for _, service := range services {
						if service["serviceClass"] != "network.among-clusters.v1" {
							filtered = append(filtered, service)
						}
					}
					services = filtered
				} else {
					return nil, err
				}
			}
		}
		return map[string]any{"tenantRef": tenant, "services": services, "pricingIncluded": false}, nil
	case "service_instance_plan", "service_instance_create":
		spec, err := normalizedServiceSpec(object(args["spec"]))
		if err != nil {
			return nil, err
		}
		serviceClass := asString(spec, "serviceClass")
		if err := requireGrantedConsumable(ctx, id, serviceClass); err != nil {
			return nil, err
		}
		if providerBacked[serviceClass] {
			if err := requireOperator(id); err != nil {
				return nil, err
			}
			boundSpec, bindErr := bindStalwartSelfIdentity(id, spec)
			if bindErr != nil {
				return nil, bindErr
			}
			spec = boundSpec
			payload := map[string]any{"name": args["name"], "spec": spec}
			path := "/v1/services/plan"
			if name == "service_instance_create" {
				path = "/v1/services"
				payload["idempotencyKey"] = args["idempotency_key"]
			}
			return controlRequestBody(ctx, tenant, path, payload)
		}
		if _, err := catalogEntry(serviceClass); err != nil {
			return nil, errors.New("service class is not published")
		}
		return nil, noLiveServiceProvisioner(serviceClass)
	case "service_instance_get":
		if candidate, err := resourceName(tenant, ref); err == nil {
			value, err := controlRequest(ctx, tenant, "/v1/services/"+url.PathEscape(candidate))
			if err == nil {
				s.projectMailboxConnections(ctx, id, []any{value})
				return value, nil
			}
			if !fallbackControl(err) {
				return nil, err
			}
		}
		legacy, err := s.instanceGet(tenant, ref)
		if err != nil {
			return nil, err
		}
		return legacyIntentOnly(legacy), nil
	case "service_instance_list":
		controlled, err := controlRequest(ctx, tenant, "/v1/services")
		if err != nil {
			return nil, err
		}
		local, err := s.instanceList(tenant)
		if err != nil {
			return nil, err
		}
		combined := []any{}
		for _, item := range local {
			combined = append(combined, legacyIntentOnly(item))
		}
		s.projectMailboxConnections(ctx, id, slice(controlled["items"]))
		combined = append(combined, slice(controlled["items"])...)
		managed, err := managedToolInstallations(ctx, tenant)
		if err != nil {
			return nil, err
		}
		for _, item := range managed {
			combined = append(combined, item.instanceProjection(tenant))
		}
		return map[string]any{"tenantRef": tenant, "instances": combined}, nil
	case "service_instance_update", "service_instance_suspend", "service_instance_resume", "service_instance_delete":
		if err := requireOperator(id); err != nil {
			return nil, err
		}
		if candidate, err := resourceName(tenant, ref); err == nil {
			current, err := controlRequest(ctx, tenant, "/v1/services/"+url.PathEscape(candidate))
			if err == nil && providerBacked[asString(object(current["spec"]), "serviceClass")] {
				if tenant == "re8ch" && asString(object(current["spec"]), "serviceClass") == "application.ledger.v1" && id.Role != "admin" {
					return nil, errors.New("Ledger requires a tenant administrator")
				}
				if name == "service_instance_update" && asString(object(current["spec"]), "serviceClass") == githubGovernanceClass {
					if tenant != "admin" || candidate != "github-enterprise-governance" || asString(object(current["status"]), "phase") != "Ready" {
						return nil, errors.New("Admin GitHub governance service instance is not Ready")
					}
					raw, marshalErr := json.Marshal(args["spec"])
					if marshalErr != nil {
						return nil, marshalErr
					}
					var input githubGovernanceInput
					if unmarshalErr := json.Unmarshal(raw, &input); unmarshalErr != nil {
						return nil, unmarshalErr
					}
					return executeGitHubGovernance(ctx, id, input)
				}
				if name == "service_instance_update" {
					return nil, errors.New("provider-backed tenant service parameters are immutable")
				}
				desired := map[string]string{"service_instance_suspend": "Suspended", "service_instance_resume": "Ready", "service_instance_delete": "Deleted"}[name]
				return controlRequestBody(ctx, tenant, "/v1/services/"+url.PathEscape(candidate)+"/lifecycle", map[string]any{"desiredState": desired, "idempotencyKey": args["idempotency_key"]})
			}
			if err != nil && !fallbackControl(err) {
				return nil, err
			}
		}
		current, err := s.instanceGet(tenant, ref)
		if err != nil {
			return nil, err
		}
		return nil, noLiveServiceProvisioner(asString(current, "service_class"))
	case "service_binding_create":
		if candidate, parseErr := resourceName(tenant, ref); parseErr == nil {
			current, controlErr := controlRequest(ctx, tenant, "/v1/services/"+url.PathEscape(candidate))
			if controlErr == nil && asString(object(current["spec"]), "serviceClass") == "registry.harbor.v1" {
				if asString(args, "binding_type") != "kubernetes:image-pull-secret" {
					return nil, errors.New("Harbor provider supports only the published Kubernetes pull-secret binding")
				}
				return projectHarborPullSecret(ctx, id, ref, current, object(args["parameters"]))
			}
			if controlErr != nil && !fallbackControl(controlErr) {
				return nil, controlErr
			}
		}
		current, err := s.instanceGet(tenant, ref)
		if err != nil {
			return nil, err
		}
		return nil, noLiveServiceProvisioner(asString(current, "service_class"))
	case "service_binding_list":
		items, err := s.serviceBindings(ctx, id, ref)
		if err != nil {
			return nil, err
		}
		managed, err := managedToolInstallations(ctx, tenant)
		if err != nil {
			return nil, err
		}
		for _, item := range managed {
			if ref == "" || ref == item.ServiceInstanceRef {
				items = append(items, item.bindingProjection(tenant))
			}
		}
		return map[string]any{"tenantRef": tenant, "bindings": items}, nil
	case "service_binding_revoke":
		if err := requireOperator(id); err != nil {
			return nil, err
		}
		return s.bindingRevoke(tenant, asString(args, "binding_ref"))
	case "usage_summary_get":
		return s.usageSummary(tenant, ref)
	case "usage_events_list":
		limit := 100
		if value, ok := args["limit"]; ok {
			limit = intValue(value)
		}
		return s.usageEvents(tenant, ref, limit)
	case "operation_get":
		return s.operationGet(tenant, asString(args, "operation_id"))
	}
	return nil, errors.New("tool is not published")
}
