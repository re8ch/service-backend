package main

import (
	"context"
	"errors"
	"net/http"
	"net/url"
	"regexp"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

var kubernetesName = regexp.MustCompile(`^[a-z0-9](?:[-a-z0-9.]*[a-z0-9])?$`)

func validKubernetesName(value string) bool {
	return len(value) <= 253 && kubernetesName.MatchString(value)
}

// reservedNamespace reports whether a namespace name is owned by the cluster or
// the platform control plane and must never be created or claimed through a
// tenant request. The list is deliberately conservative: it covers the fixed
// Kubernetes system namespaces, every "kube-" namespace, and the platform
// control namespace, none of which a tenant ever legitimately creates. Tenant
// namespaces (e.g. re8ch-<tenant>-* and personal-*) are untouched.
func reservedNamespace(namespace string) bool {
	switch namespace {
	case "default", "kube-system", "kube-public", "kube-node-lease", "re8ch-default":
		return true
	}
	return strings.HasPrefix(namespace, "kube-")
}

// namespaceOwnedByTenant returns nil only when the control plane records the
// namespace with spec.tenantRef == tenant. Unlike readyNamespace it does not
// require the namespace to be Ready, so a tenant can still delete one of its own
// namespaces that is still provisioning or already terminating; it rejects
// system namespaces and namespaces owned by any other tenant.
func namespaceOwnedByTenant(ctx context.Context, tenant, namespace string) error {
	value, err := controlRequest(ctx, tenant, "/v1/namespaces")
	if err != nil {
		return err
	}
	for _, raw := range slice(value["items"]) {
		spec := object(object(raw)["spec"])
		if spec["tenantRef"] == tenant && asString(spec, "namespaceName") == namespace {
			return nil
		}
	}
	return errors.New("namespace is not owned by the authenticated tenant")
}

func (s *server) registerNamespaceTools(ms *mcp.Server) {
	definitions, err := legacyDefinitions()
	if err != nil {
		panic(err)
	}
	for _, name := range []string{"tenant_namespace_list", "tenant_namespace_create", "tenant_namespace_delete"} {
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
				if !id.NativeAccess {
					return nil, nil, errors.New("native namespace access is not enabled for this managed tenant plan; resources are allocated through claims and service instances")
				}
				value, err := s.callNamespace(ctx, id, name, args)
				return nil, value, err
			})
	}
}

func (s *server) callNamespace(ctx context.Context, id identity, name string, args map[string]any) (any, error) {
	if name == "tenant_namespace_list" {
		result, err := controlRequest(ctx, id.Tenant, "/v1/namespaces")
		if err != nil {
			return nil, err
		}
		result["tenantRef"] = id.Tenant
		return result, nil
	}
	if id.Role != "operator" && id.Role != "admin" {
		return nil, errors.New("operator or admin role is required")
	}
	namespace, _ := args["namespace"].(string)
	if !validKubernetesName(namespace) {
		return nil, errors.New("invalid Kubernetes name")
	}
	if name == "tenant_namespace_create" {
		// Second layer: never let a tenant operator submit a cluster-reserved or
		// platform-owned namespace name. The control plane remains the authority
		// on tenant ownership for a namespace that does not exist yet, but a
		// reserved name must never reach it from a tenant request.
		if reservedNamespace(namespace) {
			return nil, errors.New("namespace name is reserved for the cluster or platform")
		}
		payload := map[string]any{"namespaceName": namespace}
		if ttl, ok := args["ttlSeconds"]; ok {
			payload["ttlSeconds"] = ttl
		}
		return controlRequestBody(ctx, id.Tenant, "/v1/namespaces", payload)
	}
	preview := map[string]any{"tenantRef": id.Tenant, "namespace": namespace, "deleted": false}
	if args["apply"] != true {
		return preview, nil
	}
	// Second layer: a tenant may only delete a namespace the control plane
	// already attributes to it (spec.tenantRef == id.Tenant). This mirrors the
	// data-plane readyNamespace guard so a caller cannot ask the control plane
	// to delete a system namespace or another tenant's namespace by name.
	if err := namespaceOwnedByTenant(ctx, id.Tenant, namespace); err != nil {
		return nil, err
	}
	operation, err := controlRequestMethod(ctx, id.Tenant, "/v1/namespaces/"+url.PathEscape(namespace), http.MethodDelete, nil)
	if err != nil {
		return nil, err
	}
	preview["deleted"], preview["operation"] = true, operation
	return preview, nil
}
