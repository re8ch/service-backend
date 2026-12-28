package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"maps"
	"net/http"
	"regexp"
	"slices"
	"sort"
	"strings"
	"sync"
)

const (
	defaultLimit = 5
	maxLimit     = 50

	managedByLabel = "tenancy.re8ch.com/managed-by"
	tenantLabel    = "tenancy.re8ch.com/tenant"
	healthPathKey  = "tenancy.re8ch.com/health-path"
	// tenant-control opens the backend's network policy only for routes with this
	// value, the platform listener and the derived hostname.
	managedByValue = "tenant-exposure-controller"
	networkGrant   = "network.tenant.v1"
	personalClass  = "personal-standard"
)

var (
	dnsLabel      = regexp.MustCompile(`^[a-z0-9](?:[-a-z0-9]{0,61}[a-z0-9])?$`)
	personalOwner = regexp.MustCompile(`^personal-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$`)
)

type exposures struct {
	kube   *kubeClient
	limits map[string]int
	// One replica runs, so this lock makes the quota and hostname checks and the
	// write that follows them one step.
	mu sync.Mutex
}

type publishInput struct {
	Namespace  string `json:"namespace,omitempty" jsonschema:"Ready namespace of your organization; defaults to its default namespace"`
	Name       string `json:"name" jsonschema:"Name of the address; it becomes part of the hostname"`
	Service    string `json:"service" jsonschema:"ClusterIP Service in the same namespace"`
	Port       int    `json:"port" jsonschema:"Port declared by the Service"`
	Path       string `json:"path,omitempty" jsonschema:"HTTP path prefix; defaults to /"`
	HealthPath string `json:"health_path,omitempty" jsonschema:"Health check path to record with the address"`
	PlanHash   string `json:"plan_hash,omitempty" jsonschema:"Exact planHash from the preview; required with apply"`
	Apply      bool   `json:"apply,omitempty" jsonschema:"Set true to publish; otherwise only a preview is returned"`
}

type withdrawInput struct {
	Namespace string `json:"namespace,omitempty" jsonschema:"Namespace of the address; defaults to the default namespace of your organization"`
	Name      string `json:"name" jsonschema:"Name of the address"`
	PlanHash  string `json:"plan_hash,omitempty" jsonschema:"Exact planHash from the preview; required with apply"`
	Apply     bool   `json:"apply,omitempty" jsonschema:"Set true to withdraw; otherwise only a preview is returned"`
}

// parseLimits reads the reviewed per-tenant quotas. A tenant not listed gets defaultLimit.
func parseLimits(raw string) (map[string]int, error) {
	limits := map[string]int{}
	if raw == "" {
		return limits, nil
	}
	if err := json.Unmarshal([]byte(raw), &limits); err != nil {
		return nil, errors.New("PUBLIC_ENDPOINT_LIMITS must be a JSON object of tenant to integer")
	}
	for tenant, limit := range limits {
		if !dnsLabel.MatchString(tenant) || limit < 1 || limit > maxLimit {
			return nil, fmt.Errorf("PUBLIC_ENDPOINT_LIMITS has an invalid entry for %q", tenant)
		}
	}
	return limits, nil
}

func (e *exposures) limit(tenant string) int {
	if limit, ok := e.limits[tenant]; ok {
		return limit
	}
	return defaultLimit
}

// hostname must stay identical to exposure_hostname in tenant-control.
func hostname(tenant, name string) string {
	label := tenant + "-" + name
	if len(label) > 63 {
		digest := sha256.Sum256([]byte(label))
		label = strings.TrimRight(label[:54], "-") + "-" + hex.EncodeToString(digest[:])[:8]
	}
	return label + ".apps.re8ch.com"
}

type tenancy struct {
	defaultNamespace string
	ready            []string
	networkGranted   bool
}

func (e *exposures) tenancy(ctx context.Context, tenant string) (tenancy, error) {
	if tenant == "admin" || tenant == personalClass || !dnsLabel.MatchString(tenant) {
		return tenancy{}, errors.New("this organization cannot hold public addresses")
	}
	resource, err := e.kube.do(ctx, http.MethodGet, tenancyAPI+"/tenants/"+tenant, nil)
	shared := false
	if errors.Is(err, errNotFound) && personalOwner.MatchString(tenant) {
		shared = true
		resource, err = e.kube.do(ctx, http.MethodGet, tenancyAPI+"/tenants/"+personalClass, nil)
	}
	if errors.Is(err, errNotFound) {
		return tenancy{}, errors.New("the organization has no runtime")
	}
	if err != nil {
		return tenancy{}, err
	}
	spec := object(resource["spec"])
	if spec["lifecycle"] != "Active" {
		return tenancy{}, errors.New("the organization is not active")
	}
	if spec["nativeAccess"] == false {
		return tenancy{}, errors.New("the organization publishes through the Catalog only")
	}
	result := tenancy{defaultNamespace: text(spec, "namespacePolicy", "defaultNamespace")}
	if shared {
		result.defaultNamespace = tenant + "-default"
	}
	for _, raw := range slice(spec["grants"]) {
		grant := object(raw)
		lifecycle, set := grant["lifecycle"]
		if grant["consumableRef"] == networkGrant && (!set || lifecycle == "Active") {
			result.networkGranted = true
		}
	}
	namespaces, err := e.kube.list(ctx, tenancyAPI+"/tenantnamespaces")
	if err != nil {
		return tenancy{}, err
	}
	for _, item := range namespaces {
		if text(item, "spec", "tenantRef") == tenant && text(item, "spec", "operation") == "EnsurePresent" && text(item, "status", "phase") == "Ready" {
			result.ready = append(result.ready, text(item, "spec", "namespaceName"))
		}
	}
	return result, nil
}

func (t tenancy) namespace(requested string) (string, error) {
	if requested == "" {
		requested = t.defaultNamespace
	}
	if requested == "" || !slices.Contains(t.ready, requested) {
		return "", errors.New("the namespace is not a ready namespace of your organization")
	}
	return requested, nil
}

func requireOperator(id identity) error {
	if id.Role != "operator" && id.Role != "admin" {
		return errors.New("operator or admin role is required")
	}
	return nil
}

func managed(route map[string]any, tenant string) bool {
	labels := object(object(route["metadata"])["labels"])
	return labels[managedByLabel] == managedByValue && labels[tenantLabel] == tenant
}

func (e *exposures) checkService(ctx context.Context, namespace, name string, port int) error {
	service, err := e.kube.do(ctx, http.MethodGet, "/api/v1/namespaces/"+namespace+"/services/"+name, nil)
	if errors.Is(err, errNotFound) {
		return errors.New("the Service does not exist in this namespace")
	}
	if err != nil {
		return err
	}
	spec := object(service["spec"])
	if kind := text(spec, "type"); (kind != "" && kind != "ClusterIP") || len(object(spec["selector"])) == 0 {
		return errors.New("the Service must be a ClusterIP Service with a selector")
	}
	for _, raw := range slice(spec["ports"]) {
		declared := object(raw)
		if number(declared["port"]) == port && (declared["protocol"] == nil || declared["protocol"] == "TCP") {
			return nil
		}
	}
	return errors.New("the Service does not declare this TCP port")
}

func validPath(value string) bool {
	return strings.HasPrefix(value, "/") && len(value) <= 1024 && !strings.ContainsFunc(value, func(r rune) bool { return r <= ' ' || r == 0x7f })
}

func desiredRoute(tenant, namespace string, in publishInput) map[string]any {
	annotations := map[string]any{}
	if in.HealthPath != "" {
		annotations[healthPathKey] = in.HealthPath
	}
	return map[string]any{
		"apiVersion": "gateway.networking.k8s.io/v1", "kind": "HTTPRoute",
		"metadata": map[string]any{"name": in.Name, "namespace": namespace, "annotations": annotations,
			"labels": map[string]any{tenantLabel: tenant, managedByLabel: managedByValue}},
		"spec": map[string]any{
			"parentRefs": []any{map[string]any{"group": "gateway.networking.k8s.io", "kind": "Gateway", "name": "re8ch-gateway-canary", "namespace": "kube-system", "sectionName": "apps-wildcard-https"}},
			"hostnames":  []any{hostname(tenant, in.Name)},
			"rules": []any{map[string]any{
				"matches":     []any{map[string]any{"path": map[string]any{"type": "PathPrefix", "value": in.Path}}},
				"backendRefs": []any{map[string]any{"name": in.Service, "port": in.Port}},
			}},
		},
	}
}

// merged changes only what this service owns, so finalizers, owners and annotations
// that others set on the route survive an update.
func merged(existing, desired map[string]any) map[string]any {
	metadata := object(existing["metadata"])
	annotations := object(metadata["annotations"])
	if annotations == nil {
		annotations = map[string]any{}
	}
	delete(annotations, healthPathKey)
	maps.Copy(annotations, object(object(desired["metadata"])["annotations"]))
	metadata["annotations"] = annotations
	return map[string]any{"apiVersion": desired["apiVersion"], "kind": desired["kind"], "metadata": metadata, "spec": desired["spec"]}
}

func planHash(plan any) string {
	raw, _ := json.Marshal(plan)
	digest := sha256.Sum256(raw)
	return hex.EncodeToString(digest[:])
}

func confirm(apply bool, supplied, expected string) error {
	if apply && supplied != expected {
		return errors.New("apply requires the exact planHash of a current preview")
	}
	return nil
}

func (e *exposures) publish(ctx context.Context, id identity, in publishInput) (map[string]any, error) {
	if err := requireOperator(id); err != nil {
		return nil, err
	}
	if in.Path == "" {
		in.Path = "/"
	}
	if !dnsLabel.MatchString(in.Name) || !dnsLabel.MatchString(in.Service) {
		return nil, errors.New("invalid address or Service name")
	}
	if in.Port < 1 || in.Port > 65535 {
		return nil, errors.New("invalid Service port")
	}
	if !validPath(in.Path) || (in.HealthPath != "" && !validPath(in.HealthPath)) {
		return nil, errors.New("invalid HTTP path")
	}
	scope, err := e.tenancy(ctx, id.Tenant)
	if err != nil {
		return nil, err
	}
	if !scope.networkGranted {
		return nil, errors.New("the organization has no active " + networkGrant + " grant")
	}
	namespace, err := scope.namespace(in.Namespace)
	if err != nil {
		return nil, err
	}
	if err := e.checkService(ctx, namespace, in.Service, in.Port); err != nil {
		return nil, err
	}

	e.mu.Lock()
	defer e.mu.Unlock()
	routes, err := e.kube.list(ctx, routeAPI+"/httproutes")
	if err != nil {
		return nil, err
	}
	host, used, limit := hostname(id.Tenant, in.Name), 0, e.limit(id.Tenant)
	var existing map[string]any
	for _, route := range routes {
		if managed(route, id.Tenant) {
			used++
		}
		if text(route, "metadata", "namespace") == namespace && text(route, "metadata", "name") == in.Name {
			existing = route
			continue
		}
		if slices.Contains(slice(object(route["spec"])["hostnames"]), any(host)) {
			// Do not say who holds it: the holder can be another organization.
			return nil, errors.New("the hostname " + host + " is already in use; choose another name")
		}
	}
	if existing != nil && !managed(existing, id.Tenant) {
		return nil, errors.New("a route that is not a managed address already uses this name")
	}
	action := "create"
	if existing != nil {
		action = "update"
	} else if used >= limit {
		return nil, fmt.Errorf("all %d public addresses of your organization are in use", limit)
	} else {
		used++
	}
	desired := desiredRoute(id.Tenant, namespace, in)
	version := text(existing, "metadata", "resourceVersion")
	hash := planHash(map[string]any{"action": action, "object": desired, "resourceVersion": version})
	result := map[string]any{"tenantRef": id.Tenant, "namespace": namespace, "name": in.Name, "action": action, "applied": false,
		"url": "https://" + host, "planHash": hash, "quota": map[string]any{"used": used, "limit": limit},
		"notice": "Anyone on the internet can open this address. Access control is up to your service."}
	if err := confirm(in.Apply, in.PlanHash, hash); err != nil {
		return nil, err
	}
	if !in.Apply {
		return result, nil
	}
	if existing == nil {
		_, err = e.kube.do(ctx, http.MethodPost, routePath(namespace, "")+"?fieldManager="+fieldManager, desired)
	} else {
		_, err = e.kube.do(ctx, http.MethodPut, routePath(namespace, in.Name)+"?fieldManager="+fieldManager, merged(existing, desired))
	}
	audit(id, action, namespace, in.Name, err)
	if err != nil {
		return nil, err
	}
	result["applied"] = true
	return result, nil
}

func (e *exposures) withdraw(ctx context.Context, id identity, in withdrawInput) (map[string]any, error) {
	if err := requireOperator(id); err != nil {
		return nil, err
	}
	if !dnsLabel.MatchString(in.Name) {
		return nil, errors.New("invalid address name")
	}
	scope, err := e.tenancy(ctx, id.Tenant)
	if err != nil {
		return nil, err
	}
	namespace, err := scope.namespace(in.Namespace)
	if err != nil {
		return nil, err
	}
	e.mu.Lock()
	defer e.mu.Unlock()
	route, err := e.kube.do(ctx, http.MethodGet, routePath(namespace, in.Name), nil)
	if errors.Is(err, errNotFound) || (err == nil && !managed(route, id.Tenant)) {
		return nil, errors.New("your organization has no managed address with this name")
	}
	if err != nil {
		return nil, err
	}
	uid, version := text(route, "metadata", "uid"), text(route, "metadata", "resourceVersion")
	hash := planHash(map[string]any{"action": "withdraw", "namespace": namespace, "name": in.Name, "uid": uid, "resourceVersion": version})
	result := map[string]any{"tenantRef": id.Tenant, "namespace": namespace, "name": in.Name, "action": "withdraw", "applied": false, "planHash": hash, "url": address(route)}
	if err := confirm(in.Apply, in.PlanHash, hash); err != nil {
		return nil, err
	}
	if !in.Apply {
		return result, nil
	}
	_, err = e.kube.do(ctx, http.MethodDelete, routePath(namespace, in.Name), map[string]any{
		"apiVersion": "v1", "kind": "DeleteOptions", "preconditions": map[string]any{"uid": uid, "resourceVersion": version}})
	audit(id, "withdraw", namespace, in.Name, err)
	if err != nil {
		return nil, err
	}
	result["applied"] = true
	return result, nil
}

func (e *exposures) list(ctx context.Context, id identity) (map[string]any, error) {
	if _, err := e.tenancy(ctx, id.Tenant); err != nil {
		return nil, err
	}
	routes, err := e.kube.list(ctx, routeAPI+"/httproutes?labelSelector="+managedByLabel+"%3D"+managedByValue+"%2C"+tenantLabel+"%3D"+id.Tenant)
	if err != nil {
		return nil, err
	}
	items := []map[string]any{}
	for _, route := range routes {
		if !managed(route, id.Tenant) {
			continue
		}
		state, reason := routeState(route)
		item := map[string]any{"name": text(route, "metadata", "name"), "namespace": text(route, "metadata", "namespace"),
			"url": address(route), "state": state, "createdAt": text(route, "metadata", "creationTimestamp")}
		if reason != "" {
			item["reason"] = reason
		}
		if rules := slice(object(route["spec"])["rules"]); len(rules) == 1 {
			rule := object(rules[0])
			if backends := slice(rule["backendRefs"]); len(backends) == 1 {
				item["service"], item["port"] = object(backends[0])["name"], object(backends[0])["port"]
			}
			if matches := slice(rule["matches"]); len(matches) == 1 {
				item["path"] = object(object(matches[0])["path"])["value"]
			}
		}
		items = append(items, item)
	}
	sort.Slice(items, func(i, j int) bool {
		return fmt.Sprint(items[i]["namespace"], "/", items[i]["name"]) < fmt.Sprint(items[j]["namespace"], "/", items[j]["name"])
	})
	return map[string]any{"tenantRef": id.Tenant, "addresses": items, "quota": map[string]any{"used": len(items), "limit": e.limit(id.Tenant)}}, nil
}

func address(route map[string]any) string {
	if hosts := slice(object(route["spec"])["hostnames"]); len(hosts) > 0 {
		return fmt.Sprint("https://", hosts[0])
	}
	return ""
}

// routeState trusts only conditions the gateway reported for the current generation.
// A gateway that stopped reconciling leaves old conditions, or none.
func routeState(route map[string]any) (string, string) {
	generation := number(object(route["metadata"])["generation"])
	parents := slice(object(route["status"])["parents"])
	if len(parents) == 0 {
		return "Pending", "the gateway has not picked up this address"
	}
	accepted, resolved := false, false
	for _, raw := range slice(object(parents[0])["conditions"]) {
		condition := object(raw)
		kind := condition["type"]
		if kind != "Accepted" && kind != "ResolvedRefs" {
			continue
		}
		if number(condition["observedGeneration"]) < generation {
			return "Pending", "the gateway has not picked up the latest change"
		}
		if condition["status"] != "True" {
			return "Failed", fmt.Sprintf("%v: %v", condition["reason"], condition["message"])
		}
		accepted, resolved = accepted || kind == "Accepted", resolved || kind == "ResolvedRefs"
	}
	if !accepted || !resolved {
		return "Pending", "the gateway has not finished checking this address"
	}
	return "Ready", ""
}

func audit(id identity, action, namespace, name string, err error) {
	outcome := "applied"
	if err != nil {
		outcome = "failed"
	}
	raw, _ := json.Marshal(map[string]string{"event": "public_address", "action": action, "tenant": id.Tenant, "actor": id.Subject, "namespace": namespace, "name": name, "outcome": outcome})
	log.Print(string(raw))
}
