package main

import (
	"context"
	_ "embed"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"net"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"strings"
	"sync/atomic"
	"syscall"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// This is the caller-scoped membership projection used when a session first
// requests tenant tools. A failed read closes the privileged gate.
func currentPlatformAdmin(ctx context.Context, bearer string) (bool, error) {
	if bearer == "" {
		return false, errors.New("user bearer required")
	}
	endpoint := os.Getenv("PLATFORM_MEMBERSHIP_URL")
	if endpoint == "" {
		endpoint = "http://supabase-identity-rest-ro.supabase-identity.svc:3000/rpc/my_tenant_runtime_memberships"
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, endpoint, nil)
	if err != nil {
		return false, err
	}
	req.Header.Set("Authorization", "Bearer "+bearer)
	req.Header.Set("Accept", "application/json")
	resp, err := (&http.Client{Timeout: 5 * time.Second, Transport: tracedInfrastructureTransport(http.DefaultTransport, endpoint, "identity.membership.http")}).Do(req)
	if err != nil {
		return false, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return false, fmt.Errorf("membership RPC returned HTTP %d", resp.StatusCode)
	}
	var memberships []struct {
		Tenant string `json:"tenant_ref"`
		Role   string `json:"tenant_role"`
	}
	if err := json.NewDecoder(io.LimitReader(resp.Body, 65536)).Decode(&memberships); err != nil {
		return false, err
	}
	for _, m := range memberships {
		if m.Tenant == "admin" && m.Role == "admin" {
			return true, nil
		}
	}
	return false, nil
}

const platformKubectlDefaultTimeout = 600

type platformKubectlInput struct {
	ClusterBindingDigest string   `json:"clusterBindingDigest,omitempty"`
	ClusterRef           string   `json:"clusterRef,omitempty"`
	Argv                 []string `json:"argv" jsonschema:"kubectl arguments as an array of strings, for example [get,--raw=/version]"`
	Stdin                string   `json:"stdin,omitempty"`
	Timeout              int      `json:"timeout,omitempty" jsonschema:"Execution timeout in seconds, from 1 to 3600; defaults to 600"`
}

type platformResourceReadInput struct {
	ClusterRef    string `json:"clusterRef,omitempty"`
	Action        string `json:"action"`
	Resource      string `json:"resource,omitempty"`
	Name          string `json:"name,omitempty"`
	Namespace     string `json:"namespace,omitempty"`
	AllNamespaces bool   `json:"allNamespaces,omitempty"`
	LabelSelector string `json:"labelSelector,omitempty"`
	FieldSelector string `json:"fieldSelector,omitempty"`
}

type platformResourceApplyInput struct {
	ClusterRef string         `json:"clusterRef,omitempty"`
	Manifest   map[string]any `json:"manifest"`
	Apply      bool           `json:"apply,omitempty"`
	PlanHash   string         `json:"planHash,omitempty"`
}

type platformResourceDeleteInput struct {
	ClusterRef string `json:"clusterRef,omitempty"`
	Resource   string `json:"resource"`
	Name       string `json:"name"`
	Namespace  string `json:"namespace,omitempty"`
	Apply      bool   `json:"apply,omitempty"`
	PlanHash   string `json:"planHash,omitempty"`
}

type platformStalwartAdminInput struct {
	Action   string         `json:"action"`
	Object   string         `json:"object,omitempty"`
	ID       string         `json:"id,omitempty"`
	Position int            `json:"position,omitempty"`
	Limit    int            `json:"limit,omitempty"`
	Patch    map[string]any `json:"patch,omitempty"`
	PlanHash string         `json:"planHash,omitempty"`
}

func platformStalwartArguments(input platformStalwartAdminInput) (string, map[string]any, error) {
	arguments := map[string]any{}
	switch input.Action {
	case "read":
		if input.Object == "" {
			return "", nil, errors.New("read requires object")
		}
		arguments["object"] = input.Object
		if input.ID != "" {
			arguments["id"] = input.ID
		}
		if input.Position != 0 {
			arguments["position"] = input.Position
		}
		if input.Limit != 0 {
			arguments["limit"] = input.Limit
		}
		return "stalwart.admin.read", arguments, nil
	case "plan":
		if input.Object == "" || input.ID == "" || len(input.Patch) == 0 {
			return "", nil, errors.New("plan requires object, id, and patch")
		}
		arguments["object"], arguments["id"], arguments["patch"] = input.Object, input.ID, input.Patch
		return "stalwart.admin.plan", arguments, nil
	case "apply":
		if input.PlanHash == "" {
			return "", nil, errors.New("apply requires planHash")
		}
		arguments["planHash"] = input.PlanHash
		return "stalwart.admin.apply", arguments, nil
	default:
		return "", nil, errors.New("action must be read, plan, or apply")
	}
}

type platformNodeInput struct {
	Name string `json:"name,omitempty"`
}

type platformNodeExecInput struct {
	Name    string   `json:"name"`
	Argv    []string `json:"argv"`
	Timeout int      `json:"timeout,omitempty"`
}

var platformResourceName = regexp.MustCompile(`^[a-z0-9][a-z0-9.-]{0,252}$`)

var platformPostgresDatabases = map[string]struct{}{
	"ledger":         {},
	"re8ch_identity": {},
	"re8ch_billing":  {},
	"re8ch_commerce": {},
}

const platformPGRe8chExecutorRoleDigest = "sha256:bda0c24c08c00bb7cb3299edeae4df73560c12fd36182c1ff936ce0c04757551"
const platformSupabaseIdentityExecutorRoleDigest = "sha256:ca84858e07129e3a011d027bf150a9f081399ab89b8fd19275691a61e235652c"

type platformReviewedRoleTakeover struct {
	namespace string
	name      string
	policy    string
}

var platformReviewedRoleTakeovers = map[string]platformReviewedRoleTakeover{
	platformPGRe8chExecutorRoleDigest: {
		namespace: "supabase-pg-re8ch",
		name:      "identity-access-domain-supabase-pg-re8ch",
		policy:    "root-seed/identity-access-pg-re8ch-executor-access",
	},
	platformSupabaseIdentityExecutorRoleDigest: {
		namespace: "supabase-identity",
		name:      "identity-access-domain-supabase-identity",
		policy:    "root-seed/identity-access-supabase-identity-executor-access",
	},
}

func platformFieldOwnershipTakeover(manifest, binding map[string]any) (map[string]any, bool) {
	metadata := object(manifest["metadata"])
	digest, err := canonicalHash(manifest)
	if err != nil || asString(binding, "clusterRef") != "re8ch" || asString(manifest, "apiVersion") != "rbac.authorization.k8s.io/v1" || asString(manifest, "kind") != "Role" {
		return nil, false
	}
	namespace, name := asString(metadata, "namespace"), asString(metadata, "name")
	reviewed, ok := platformReviewedRoleTakeovers[digest]
	if !ok || namespace != reviewed.namespace || name != reviewed.name {
		return nil, false
	}
	return map[string]any{
		"policy":         reviewed.policy,
		"manifestDigest": digest,
	}, true
}

func nativePlatformCommandSucceeded(result *mcp.CallToolResult) bool {
	if result == nil || result.IsError {
		return false
	}
	for _, content := range result.Content {
		text, ok := content.(*mcp.TextContent)
		if !ok {
			continue
		}
		var status struct {
			ExitCode *int `json:"exitCode"`
		}
		if json.Unmarshal([]byte(text.Text), &status) == nil && status.ExitCode != nil {
			return *status.ExitCode == 0
		}
	}
	if value, ok := result.StructuredContent.(map[string]any); ok {
		if exitCode, present := value["exitCode"]; present {
			switch code := exitCode.(type) {
			case float64:
				return code == 0
			case int:
				return code == 0
			default:
				return false
			}
		}
	}
	return true
}

func validatePlatformPostgresInput(input map[string]any) error {
	database, _ := input["database"].(string)
	if _, allowed := platformPostgresDatabases[database]; !allowed {
		return errors.New("database is not in the Re8CH Admin system allowlist")
	}
	for _, forbidden := range []string{"host", "hostname", "user", "username", "password", "secret", "token", "credential"} {
		if _, present := input[forbidden]; present {
			return errors.New("connection and credential inputs are not accepted")
		}
	}
	return nil
}

func callNativePlatformTool(ctx context.Context, s *server, name string, arguments map[string]any) (nativeResult *mcp.CallToolResult, nativeErr error) {
	ctx, finishDiagnostic := diagnosticPhase(ctx, "platform.native")
	defer func() {
		failure := nativeErr
		if failure == nil {
			failure = nativeDiagnosticOutcome(ctx, nativeResult)
		}
		finishDiagnostic(failure)
	}()
	if (name == "kubectl.exec" || strings.HasPrefix(name, "kube.") || name == "nodes.list" || name == "nodes.get") && arguments["clusterRef"] == nil {
		var err error
		arguments, err = platformClusterArguments(ctx, s, "re8ch", arguments)
		if err != nil {
			return nil, err
		}
	}
	value, err := s.moduleRegistry().call(ctx, "native", func(session *mcp.ClientSession) (any, error) {
		return session.CallTool(ctx, &mcp.CallToolParams{Name: name, Arguments: arguments})
	})
	if err != nil {
		return nil, err
	}
	result, ok := value.(*mcp.CallToolResult)
	if !ok {
		return nil, errors.New("native platform backend returned an invalid result")
	}
	if digest, bound := arguments["clusterBindingDigest"].(string); bound {
		if id, identityErr := identityFrom(ctx); identityErr == nil {
			audit := map[string]any{"event": "platform-cluster-operation", "actorRef": "sha256:" + sha256Hex(id.Subject),
				"organizationRef": id.Tenant, "clusterRef": arguments["clusterRef"], "bindingDigest": digest, "tool": name, "isError": result.IsError}
			if result.Meta == nil {
				result.Meta = mcp.Meta{}
			}
			result.Meta["re8ch.com/cluster-binding"] = audit
			encoded, _ := json.Marshal(audit)
			log.Print(string(encoded))
		}
	}
	return result, nil
}

func platformResourceArgv(input platformResourceReadInput) ([]string, error) {
	switch input.Action {
	case "discover":
		if input.Resource != "" || input.Name != "" || input.Namespace != "" || input.AllNamespaces || input.LabelSelector != "" || input.FieldSelector != "" {
			return nil, errors.New("discover does not accept resource filters")
		}
		return []string{"api-resources", "-o", "wide"}, nil
	case "list", "get":
	default:
		return nil, errors.New("action must be discover, list, or get")
	}
	resource := strings.ToLower(strings.TrimSpace(input.Resource))
	if !platformResourceName.MatchString(resource) {
		return nil, errors.New("resource must be a Kubernetes API resource name")
	}
	base := strings.Split(resource, ".")[0]
	if base == "secret" || base == "secrets" {
		return nil, errors.New("Secret values are not readable; use tenant_secret_metadata_list for metadata")
	}
	if input.Namespace != "" && !validKubernetesName(input.Namespace) {
		return nil, errors.New("invalid Kubernetes namespace")
	}
	if input.AllNamespaces && input.Namespace != "" {
		return nil, errors.New("namespace and allNamespaces are mutually exclusive")
	}
	if input.Action == "get" && !validKubernetesName(input.Name) {
		return nil, errors.New("get requires a valid resource name")
	}
	if input.Action == "list" && input.Name != "" {
		return nil, errors.New("list does not accept a resource name")
	}
	argv := []string{"get", resource}
	if input.Name != "" {
		argv = append(argv, input.Name)
	}
	if input.AllNamespaces {
		argv = append(argv, "--all-namespaces")
	} else if input.Namespace != "" {
		argv = append(argv, "--namespace", input.Namespace)
	}
	if input.LabelSelector != "" {
		argv = append(argv, "--selector="+input.LabelSelector)
	}
	if input.FieldSelector != "" {
		argv = append(argv, "--field-selector="+input.FieldSelector)
	}
	return append(argv, "--show-managed-fields=false", "-o", "json"), nil
}

func platformMutationPlan(action string, arguments any) (string, error) {
	value, err := json.Marshal(map[string]any{"action": action, "arguments": arguments})
	if err != nil {
		return "", err
	}
	return sha256Hex(string(value)), nil
}

type controlPlaneAuthenticationInput struct {
	CommitSHA string `json:"commitSha" jsonschema:"Full reviewed service-backend main commit SHA"`
	Apply     bool   `json:"apply,omitempty" jsonschema:"Apply the exact plan; false performs server-side dry-run"`
	PlanHash  string `json:"planHash,omitempty" jsonschema:"Exact plan hash returned by the dry-run"`
}

type platformBackend struct {
	URL               string `json:"url"`
	AuthMode          string `json:"authMode,omitempty"`
	Namespace         string `json:"namespace"`
	Secret            string `json:"secret"`
	SecretKey         string `json:"secretKey"`
	UsernameSecretKey string `json:"usernameSecretKey,omitempty"`
	PasswordSecretKey string `json:"passwordSecretKey,omitempty"`
	Header            string `json:"header"`
}

// Defaults are also published as the GitOps module registry. Runtime configuration
// is data: changing a backend endpoint does not require a gateway rebuild.
//
//go:embed platform-modules.json
var defaultPlatformModules []byte

var platformBackends = mustDefaultPlatformBackends()

func mustDefaultPlatformBackends() map[string]platformBackend {
	registry, err := decodePlatformRegistry(defaultPlatformModules)
	if err != nil {
		panic(err)
	}
	return registry.Backends
}

func platformCredential(ctx context.Context, backend platformBackend) (string, error) {
	if backend.AuthMode == "none" {
		return "", nil
	}
	if backend.Secret == "admin-vmcp-backend-auth" && backend.Namespace == "tenant-infrastructure" {
		value := os.Getenv("SERVICE_API_TOKEN")
		if value == "" {
			return "", errors.New("missing tenant admin backend credential")
		}
		return value, nil
	}
	secret, err := platformCredentialSecret(ctx, "/api/v1/namespaces/"+backend.Namespace+"/secrets/"+backend.Secret, kubeRequest)
	if err != nil {
		return "", err
	}
	data, ok := secret["data"].(map[string]any)
	if !ok {
		return "", errors.New("invalid platform credential")
	}
	encoded, ok := data[backend.SecretKey].(string)
	if !ok {
		return "", errors.New("missing platform credential")
	}
	value, err := base64.StdEncoding.DecodeString(encoded)
	if err != nil || len(value) == 0 {
		return "", errors.New("invalid platform credential")
	}
	return string(value), nil
}

func platformBasicCredentials(ctx context.Context, backend platformBackend) (string, string, error) {
	return platformBasicCredentialsWith(ctx, backend, kubeRequest)
}

func platformBasicCredentialsWith(ctx context.Context, backend platformBackend, request func(context.Context, string, string, any) (map[string]any, error)) (string, string, error) {
	secret, err := platformCredentialSecret(ctx, "/api/v1/namespaces/"+backend.Namespace+"/secrets/"+backend.Secret, request)
	if err != nil {
		return "", "", err
	}
	data, ok := secret["data"].(map[string]any)
	if !ok {
		return "", "", errors.New("invalid platform Basic credential")
	}
	decode := func(key string) (string, error) {
		encoded, ok := data[key].(string)
		if !ok {
			return "", errors.New("missing platform Basic credential")
		}
		value, err := base64.StdEncoding.DecodeString(encoded)
		if err != nil || len(value) == 0 {
			return "", errors.New("invalid platform Basic credential")
		}
		return string(value), nil
	}
	username, err := decode(backend.UsernameSecretKey)
	if err != nil {
		return "", "", err
	}
	if strings.Contains(username, ":") {
		return "", "", errors.New("invalid platform Basic username")
	}
	password, err := decode(backend.PasswordSecretKey)
	if err != nil {
		return "", "", err
	}
	return username, password, nil
}

// Retry only this idempotent credential GET, never an MCP tool invocation.
func platformCredentialSecret(ctx context.Context, path string, request func(context.Context, string, string, any) (map[string]any, error)) (map[string]any, error) {
	for attempt := 0; attempt < 2; attempt++ {
		if err := ctx.Err(); err != nil {
			return nil, err
		}
		deadline, cancel := context.WithTimeout(ctx, 5*time.Second)
		secret, err := request(deadline, http.MethodGet, path, nil)
		cancel()
		if err == nil {
			return secret, nil
		}
		if ctx.Err() != nil {
			return nil, ctx.Err()
		}
		if attempt == 1 || !transientCredentialRead(err) {
			return nil, err
		}
		timer := time.NewTimer(100 * time.Millisecond)
		select {
		case <-ctx.Done():
			timer.Stop()
			return nil, ctx.Err()
		case <-timer.C:
		}
	}
	panic("unreachable")
}

func transientCredentialRead(err error) bool {
	var status kubeResponseError
	if errors.As(err, &status) {
		return status.Status == 429 || status.Status == 502 || status.Status == 503 || status.Status == 504
	}
	// A decoder EOF is malformed API data, not a transport retry signal.
	var request *url.Error
	if !errors.As(err, &request) {
		return false
	}
	var network net.Error
	return (errors.As(request.Err, &network) && network.Timeout()) ||
		errors.Is(request.Err, context.DeadlineExceeded) || errors.Is(request.Err, io.EOF) ||
		errors.Is(request.Err, io.ErrUnexpectedEOF) || errors.Is(request.Err, syscall.ECONNRESET)
}

type platformAuthTransport struct {
	base            http.RoundTripper
	token           string
	header          string
	connecting      *atomic.Bool
	connectDeadline time.Time
}

type platformBasicAuthTransport struct {
	base     http.RoundTripper
	username string
	password string
}

func (t platformBasicAuthTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	copy := req.Clone(req.Context())
	copy.SetBasicAuth(t.username, t.password)
	return t.base.RoundTrip(copy)
}

func (t platformAuthTransport) RoundTrip(req *http.Request) (*http.Response, error) {
	ctx := req.Context()
	cancel := func() {}
	if t.connecting != nil && t.connecting.Load() {
		ctx, cancel = context.WithDeadline(ctx, t.connectDeadline)
	}
	copy := req.Clone(ctx)
	if t.header == "Authorization" {
		copy.Header.Set("Authorization", "Bearer "+t.token)
	} else {
		copy.Header.Set(t.header, t.token)
	}
	response, err := t.base.RoundTrip(copy)
	if err != nil {
		cancel()
		return nil, err
	}
	response.Body = &platformResponseBody{ReadCloser: response.Body, cancel: cancel}
	return response, nil
}

type platformResponseBody struct {
	io.ReadCloser
	cancel context.CancelFunc
}

func (b *platformResponseBody) Close() error { defer b.cancel(); return b.ReadCloser.Close() }

func withPlatformBackend(ctx context.Context, name string, fn func(*mcp.ClientSession) (any, error)) (any, error) {
	registry := newPlatformRegistry("")
	defer registry.close()
	return registry.call(ctx, name, fn)
}

func platformIdentity(ctx context.Context) (identity, error) {
	id, err := identityFrom(ctx)
	if err != nil {
		return identity{}, err
	}
	if id.Service || id.Tenant == "" || !id.PlatformAdmin {
		return identity{}, errors.New("platform admin membership required for this session")
	}
	return id, nil
}

func (s *server) registerPlatformTools(ms *mcp.Server) {
	s.registerCatalogSessionProbe(ms)
	s.registerPlatformClusterTools(ms)
	s.registerAgentSessionTool(ms)
	mcp.AddTool(ms, &mcp.Tool{Name: "platform_collaboration_adopt", Description: "Preview or apply an exact mailbox-instance credential adoption for one workload subject. Human Admin membership is required; the server derives mailbox ownership and provider reference from the service instance. No credential material is returned.", Annotations: toolAnnotations("platform_collaboration_adopt")}, func(ctx context.Context, _ *mcp.CallToolRequest, in platformCollaborationAdoptionInput) (*mcp.CallToolResult, any, error) {
		value, err := s.adoptPlatformCollaboration(ctx, in)
		return nil, value, err
	})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_database_governance_inventory"), Name: "platform_database_governance_inventory", Description: "Return the fixed Admin-protected database governance inventory, allowed databases, operations, write guards, and opaque credential reference. The active organization must be admin; no secret material is returned."},
		func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
			if _, err := adminDatabaseIdentity(ctx); err != nil {
				return nil, nil, err
			}
			inventory, hash, err := adminDatabaseInventory()
			if err != nil {
				return nil, nil, err
			}
			inventory["inventoryHash"] = hash
			return nil, inventory, nil
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_litellm_openoauth_credential_project"), Name: "platform_litellm_openoauth_credential_project", Description: "Preview or project one brokered pg-identity OpenOAuth credential to the exact llm-gateway/litellm-gotrue-sso Secret through the bounded cloud SSA executor. Secret material is never returned. Re8ch Admin membership and the exact preview planHash are required.", InputSchema: json.RawMessage(`{"type":"object","properties":{"credentialRef":{"type":"string","pattern":"^credential://open-oauth/re8ch/[0-9a-f-]{36}$"},"apply":{"type":"boolean","default":false},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"required":["credentialRef"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, "credentials.litellm-openoauth.project", input)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_service_openoauth_credential_project"), Name: "platform_service_openoauth_credential_project", Description: "Preview or project one brokered pg-identity OpenOAuth credential to a fixed Harbor, Grafana, or Agent Rendering Secret through the bounded cloud SSA executor. Secret material is never returned.", InputSchema: json.RawMessage(`{"type":"object","properties":{"service":{"type":"string","enum":["harbor","grafana","rendering"]},"credentialRef":{"type":"string","pattern":"^credential://open-oauth/re8ch/[0-9a-f-]{36}$"},"apply":{"type":"boolean","default":false},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"required":["service","credentialRef"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			service, _ := input["service"].(string)
			if service != "harbor" && service != "grafana" && service != "rendering" {
				return nil, nil, errors.New("service must be harbor, grafana, or rendering")
			}
			arguments := make(map[string]any, len(input)-1)
			for key, value := range input {
				if key != "service" {
					arguments[key] = value
				}
			}
			result, err := callNativePlatformTool(ctx, s, "credentials."+service+"-openoauth.project", arguments)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_agent_federation_webhook_credential_project"), Name: "platform_agent_federation_webhook_credential_project", Description: "Preview or project the fixed Re8ch tenant-brokered HMAC to the Agent Federation webhook Secret through the bounded cloud SSA executor. Secret material is never returned.", InputSchema: json.RawMessage(`{"type":"object","properties":{"credentialRef":{"type":"string","enum":["credential://tenant-secret/re8ch/re8ch-default/agent-federation-webhook-source"]},"apply":{"type":"boolean","default":false},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"required":["credentialRef"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, "credentials.agent-federation-webhook.project", input)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_agent_federation_collaboration_webhook_credential_project"), Name: "platform_agent_federation_collaboration_webhook_credential_project", Description: "Preview or project the fixed Re8ch tenant-brokered HMAC to the Agent Federation Collaboration App webhook Secret through the bounded cloud SSA executor. Secret material is never returned.", InputSchema: json.RawMessage(`{"type":"object","properties":{"credentialRef":{"type":"string","enum":["credential://tenant-secret/re8ch/re8ch-default/agent-federation-collaboration-webhook-source"]},"apply":{"type":"boolean","default":false},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"required":["credentialRef"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, "credentials.agent-federation-collaboration-webhook.project", input)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_harbor_openoauth_reconcile"), Name: "platform_harbor_openoauth_reconcile", Description: "Preview or switch Harbor web authentication to the fixed pg-identity OIDC client, then read back the effective native configuration. The local administrator recovery URL remains available.", InputSchema: json.RawMessage(`{"type":"object","properties":{"apply":{"type":"boolean","default":false},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, "harbor.openoauth.reconcile", input)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_harbor_openoauth_identity_migrate"), Name: "platform_harbor_openoauth_identity_migrate", Description: "Preview or apply the fixed membership-preserving Harbor local-user to pg-identity migration before the OIDC cutover. Four one-to-one verified bindings, the exact planHash, and Re8ch Admin membership are required; project_member rows are never changed.", InputSchema: json.RawMessage(`{"type":"object","properties":{"bindings":{"type":"array","minItems":4,"maxItems":4,"items":{"type":"object","properties":{"userId":{"type":"integer","minimum":2},"subject":{"type":"string","pattern":"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"},"credentialRef":{"type":"string","pattern":"^credential://harbor/[a-z0-9](?:[-a-z0-9]*[a-z0-9])?/[0-9a-f]{32}$"}},"required":["userId","subject"],"additionalProperties":false}},"apply":{"type":"boolean","default":false},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"required":["bindings"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, "harbor.openoauth.identity-migrate", input)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_postgres_admin_sql"), Name: "platform_postgres_admin_sql", Description: "Run bounded SQL against the adopted pg-re8ch PostgreSQL authority. The active organization must be admin. Read the governance inventory first; writes require its exact inventoryHash, approvalId, preview planHash, and idempotencyKey. Credential material is never returned.", InputSchema: json.RawMessage(`{"type":"object","properties":{"database":{"type":"string"},"sql":{"type":"string"},"readOnly":{"type":"boolean","default":true},"transactional":{"type":"boolean","default":true},"approvalId":{"type":"string"},"inventoryHash":{"type":"string","pattern":"^[0-9a-f]{64}$"},"idempotencyKey":{"type":"string","minLength":8,"maxLength":128},"apply":{"type":"boolean","default":false},"planHash":{"type":"string"},"maxRows":{"type":"integer","minimum":1,"maximum":1000,"default":100},"timeoutSeconds":{"type":"integer","minimum":1,"maximum":120,"default":30}},"required":["database","sql"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			result, err := s.callAdminDatabaseSQL(ctx, input)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_ledger_postgrest_credential_rotate"), Name: "platform_ledger_postgrest_credential_rotate", Description: "Plan or rotate only the managed ledger/ledger_pgrst login and stage its opaque Credential Broker reference at database-updated for the separate projection/restart/verify chain. The active organization must be admin. This tool never marks recovery ready; password and DSN material are never accepted or returned.", InputSchema: json.RawMessage(`{"type":"object","properties":{"approvalId":{"type":"string"},"inventoryHash":{"type":"string","pattern":"^[0-9a-f]{64}$"},"idempotencyKey":{"type":"string","minLength":8,"maxLength":128},"apply":{"type":"boolean","default":false},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"required":["approvalId","inventoryHash","idempotencyKey"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
			result, err := s.callLedgerPostgRESTCredentialRotate(ctx, input)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_observability_status"), Name: "platform_observability_status", Description: "Return fixed system Grafana, metrics, logs, traces, alerts and cost health for Re8CH Admin without arbitrary queries, tenant data, or credentials."},
		func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			value, err := s.moduleRegistry().call(ctx, "cloud", func(session *mcp.ClientSession) (any, error) {
				return session.CallTool(ctx, &mcp.CallToolParams{Name: "get_observability_platform_status", Arguments: map[string]any{}})
			})
			if err != nil {
				return nil, nil, err
			}
			return value.(*mcp.CallToolResult), nil, nil
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_stalwart_status"), Name: "platform_stalwart_status", Description: "Return fixed, credential-free Stalwart and mailbox provisioner workload status from mail-system for Re8CH Admin."},
		func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, "kubectl.exec", map[string]any{"argv": []string{"get", "deployments,statefulsets", "--namespace", "mail-system", "--selector=app.kubernetes.io/name in (stalwart,stalwart-mailbox-provisioner)", "--show-managed-fields=false", "-o", "json"}, "timeout": 120})
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_stalwart_admin"), Name: "platform_stalwart_admin", Description: "Read bounded Stalwart account/domain metadata or plan/apply reviewed description and quota changes. Re8CH Admin membership is required; endpoints, credentials, mail content, arbitrary patches, and recovery credentials are never accepted or returned.", InputSchema: json.RawMessage(`{"type":"object","properties":{"action":{"type":"string","enum":["read","plan","apply"]},"object":{"type":"string","enum":["Account","Domain"]},"id":{"type":"string","pattern":"^[A-Za-z0-9_-]{1,128}$"},"position":{"type":"integer","minimum":0,"maximum":1000000},"limit":{"type":"integer","minimum":1,"maximum":50,"default":25},"patch":{"type":"object","minProperties":1,"additionalProperties":false,"properties":{"description":{"type":["string","null"],"maxLength":512},"quotas":{"type":"object","minProperties":1,"additionalProperties":false,"properties":{"maxDiskQuota":{"type":"integer","minimum":1,"maximum":1099511627776},"maxEmails":{"type":"integer","minimum":1,"maximum":1000000000},"maxMailboxes":{"type":"integer","minimum":1,"maximum":1000000000},"maxCalendars":{"type":"integer","minimum":1,"maximum":1000000000},"maxCalendarEvents":{"type":"integer","minimum":1,"maximum":1000000000},"maxFiles":{"type":"integer","minimum":1,"maximum":1000000000},"maxFolders":{"type":"integer","minimum":1,"maximum":1000000000}}}}},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"}},"required":["action"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input platformStalwartAdminInput) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			name, arguments, err := platformStalwartArguments(input)
			if err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, name, arguments)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_kubernetes_resource_read"), Name: "platform_kubernetes_resource_read", Description: "Discover every Kubernetes API resource type or read a named/listed non-Secret resource from a reviewed clusterRef (default self/re8ch). Re8ch Admin membership is required. Secret values are never returned.", InputSchema: json.RawMessage(`{"type":"object","properties":{"action":{"type":"string","enum":["discover","list","get"]},"resource":{"type":"string","description":"API resource name such as deployments.apps or ciliumnetworkpolicies.cilium.io"},"name":{"type":"string"},"namespace":{"type":"string"},"allNamespaces":{"type":"boolean"},"labelSelector":{"type":"string"},"fieldSelector":{"type":"string"},"clusterRef":{"type":"string","description":"Reviewed callable clusterRef from platform_cluster_bindings_list; omission preserves the existing self cluster."}},"required":["action"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input platformResourceReadInput) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			argv, err := platformResourceArgv(input)
			if err != nil {
				return nil, nil, err
			}
			arguments, err := platformClusterArguments(ctx, s, input.ClusterRef, map[string]any{"argv": argv, "timeout": 120})
			if err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, "kubectl.exec", arguments)
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_kubernetes_resource_apply"), Name: "platform_kubernetes_resource_apply", Description: "Server-side dry-run or apply one complete non-Secret Kubernetes object in any namespace or at cluster scope through a reviewed clusterRef (default self/re8ch). Re8ch Admin membership and an exact preview planHash are required for apply. Secret payloads require an approved write-only credential broker.", InputSchema: json.RawMessage(`{"type":"object","properties":{"manifest":{"type":"object","description":"Complete Kubernetes object including apiVersion, kind and metadata.name"},"apply":{"type":"boolean"},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"},"clusterRef":{"type":"string","description":"Reviewed callable clusterRef from platform_cluster_bindings_list; omission preserves the existing self cluster."}},"required":["manifest"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input platformResourceApplyInput) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			if hasSecretPayload(input.Manifest) {
				return nil, nil, errors.New("Secret payloads require an approved write-only credential broker")
			}
			metadata := object(input.Manifest["metadata"])
			if asString(input.Manifest, "apiVersion") == "" || asString(input.Manifest, "kind") == "" || !validKubernetesName(asString(metadata, "name")) {
				return nil, nil, errors.New("manifest apiVersion, kind and metadata.name are required")
			}
			binding, err := platformClusterArguments(ctx, s, input.ClusterRef, map[string]any{})
			if err != nil {
				return nil, nil, err
			}
			planInput := map[string]any{"manifest": input.Manifest, "cluster": binding}
			takeover, reviewedTakeover := platformFieldOwnershipTakeover(input.Manifest, binding)
			if reviewedTakeover {
				planInput["fieldOwnershipTakeover"] = takeover
			}
			planHash, err := platformMutationPlan("apply", planInput)
			if err != nil {
				return nil, nil, err
			}
			if input.Apply && input.PlanHash != planHash {
				return nil, nil, errors.New("apply requires the exact planHash returned by preview")
			}
			arguments := map[string]any{"resource": strings.ToLower(asString(input.Manifest, "kind")), "name": asString(metadata, "name"), "manifest": input.Manifest}
			for key, value := range binding {
				arguments[key] = value
			}
			if namespace := asString(metadata, "namespace"); namespace != "" {
				if !validKubernetesName(namespace) {
					return nil, nil, errors.New("invalid manifest namespace")
				}
				arguments["namespace"] = namespace
			}
			if !input.Apply && !reviewedTakeover {
				manifest, _ := json.Marshal(input.Manifest)
				preview := map[string]any{"argv": []string{"apply", "--server-side", "--dry-run=server", "--field-manager=" + nativeKubernetesApplyFieldManager, "-f", "-", "-o", "name"}, "stdin": string(manifest), "timeout": 120}
				for key, value := range binding {
					preview[key] = value
				}
				result, callErr := callNativePlatformTool(ctx, s, "kubectl.exec", preview)
				return result, map[string]any{"planHash": planHash, "applied": false}, callErr
			}
			if reviewedTakeover {
				arguments["dryRun"] = !input.Apply
			}
			result, callErr := callNativePlatformTool(ctx, s, "kube.resource.apply", arguments)
			return result, map[string]any{"planHash": planHash, "applied": input.Apply && callErr == nil && nativePlatformCommandSucceeded(result), "fieldOwnershipTakeover": takeover}, callErr
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_kubernetes_resource_delete"), Name: "platform_kubernetes_resource_delete", Description: "Preview or delete one Kubernetes object in any namespace or at cluster scope through a reviewed clusterRef (default self/re8ch). Re8ch Admin membership and the exact preview planHash are required for deletion.", InputSchema: json.RawMessage(`{"type":"object","properties":{"resource":{"type":"string"},"name":{"type":"string"},"namespace":{"type":"string"},"apply":{"type":"boolean"},"planHash":{"type":"string","pattern":"^[0-9a-f]{64}$"},"clusterRef":{"type":"string","description":"Reviewed callable clusterRef from platform_cluster_bindings_list; omission preserves the existing self cluster."}},"required":["resource","name"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input platformResourceDeleteInput) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			input.Resource = strings.ToLower(strings.TrimSpace(input.Resource))
			if !platformResourceName.MatchString(input.Resource) || !validKubernetesName(input.Name) || input.Namespace != "" && !validKubernetesName(input.Namespace) {
				return nil, nil, errors.New("valid resource, name and optional namespace are required")
			}
			planArguments := map[string]any{"resource": input.Resource, "name": input.Name, "namespace": input.Namespace}
			binding, err := platformClusterArguments(ctx, s, input.ClusterRef, map[string]any{})
			if err != nil {
				return nil, nil, err
			}
			for key, value := range binding {
				planArguments[key] = value
			}
			planHash, _ := platformMutationPlan("delete", planArguments)
			if input.Apply && input.PlanHash != planHash {
				return nil, nil, errors.New("delete requires the exact planHash returned by preview")
			}
			arguments := map[string]any{"resource": input.Resource, "name": input.Name}
			for key, value := range binding {
				arguments[key] = value
			}
			argv := []string{"delete", input.Resource, input.Name, "--dry-run=server", "-o", "name"}
			if input.Namespace != "" {
				arguments["namespace"] = input.Namespace
				argv = append(argv, "--namespace", input.Namespace)
			}
			if !input.Apply {
				preview := map[string]any{"argv": argv, "timeout": 120}
				for key, value := range binding {
					preview[key] = value
				}
				result, callErr := callNativePlatformTool(ctx, s, "kubectl.exec", preview)
				return result, map[string]any{"planHash": planHash, "deleted": false}, callErr
			}
			result, callErr := callNativePlatformTool(ctx, s, "kube.resource.delete", arguments)
			return result, map[string]any{"planHash": planHash, "deleted": callErr == nil}, callErr
		})
	requireSSHBrokerBinding := func(ctx context.Context) error {
		instances, err := controlRequest(ctx, "admin", "/v1/services")
		if err != nil {
			return errors.New("SSH broker binding discovery failed")
		}
		bindings := providerBindings(slice(instances["items"]), "admin", "service://admin/ssh-broker")
		if len(bindings) != 1 || asString(bindings[0], "accessRef") != "capability://ssh-broker/admin/default" {
			return errors.New("a Ready Admin SSH broker service binding is required")
		}
		return nil
	}
	callSSHBroker := func(ctx context.Context, tool string, arguments map[string]any) (*mcp.CallToolResult, error) {
		value, err := s.moduleRegistry().call(ctx, "ssh", func(session *mcp.ClientSession) (any, error) {
			return session.CallTool(ctx, &mcp.CallToolParams{Name: tool, Arguments: arguments})
		})
		if err != nil {
			return nil, err
		}
		return value.(*mcp.CallToolResult), nil
	}
	for _, definition := range []struct {
		name, backend, description string
	}{
		{"platform_nodes_list", "nodes.list", "List nodes in the directly connected RE8CH platform cluster."},
		{"platform_nodes_get", "nodes.get", "Read one node from the directly connected RE8CH platform cluster."},
		{"platform_nodes_reachability", "nodes.reachability", "Check one platform node's bounded reachability signals."},
	} {
		definition := definition
		mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations(definition.name), Name: definition.name, Description: definition.description},
			func(ctx context.Context, _ *mcp.CallToolRequest, input platformNodeInput) (*mcp.CallToolResult, any, error) {
				id, err := platformIdentity(ctx)
				if err != nil {
					return nil, nil, err
				}
				if definition.backend == "nodes.reachability" {
					if err := requireSSHBrokerBinding(ctx); err != nil {
						return nil, nil, err
					}
				}
				arguments := map[string]any{}
				if definition.backend != "nodes.list" {
					if !validKubernetesName(input.Name) {
						return nil, nil, errors.New("valid node name required")
					}
					arguments["name"] = input.Name
				}
				if definition.backend == "nodes.reachability" {
					arguments["actor"] = id.Subject
					result, err := callSSHBroker(ctx, "ssh.reachability", arguments)
					return result, nil, err
				}
				result, err := callNativePlatformTool(ctx, s, definition.backend, arguments)
				return result, nil, err
			})
	}
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_node_ssh_exec"), Name: "platform_node_ssh_exec", Description: "Execute one argv command through the independently bound audited SSH broker. Re8ch Admin membership is required."},
		func(ctx context.Context, _ *mcp.CallToolRequest, input platformNodeExecInput) (*mcp.CallToolResult, any, error) {
			id, err := platformIdentity(ctx)
			if err != nil {
				return nil, nil, err
			}
			if err := requireSSHBrokerBinding(ctx); err != nil {
				return nil, nil, err
			}
			if !validKubernetesName(input.Name) || len(input.Argv) == 0 {
				return nil, nil, errors.New("valid node name and argv are required")
			}
			if input.Timeout == 0 {
				input.Timeout = 30
			}
			if input.Timeout < 1 || input.Timeout > 3600 {
				return nil, nil, errors.New("node command timeout must be between 1 and 3600 seconds")
			}
			result, err := callSSHBroker(ctx, "ssh.exec", map[string]any{"name": input.Name, "argv": input.Argv, "timeout": input.Timeout, "actor": id.Subject})
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("ssh_broker_targets_list"), Name: "ssh_broker_targets_list", Description: "List targets published by the Ready Admin SSH broker service binding."},
		func(ctx context.Context, _ *mcp.CallToolRequest, _ struct{}) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			if err := requireSSHBrokerBinding(ctx); err != nil {
				return nil, nil, err
			}
			result, err := callSSHBroker(ctx, "ssh.targets.list", map[string]any{})
			return result, nil, err
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("reconcile_control_plane_authentication_config"), Name: "reconcile_control_plane_authentication_config", Description: "Plan or apply the reviewed kube-apiserver authentication configuration and its node-local reconciler. Offline control-plane nodes converge when they return; this never restarts K3s."},
		func(ctx context.Context, _ *mcp.CallToolRequest, input controlPlaneAuthenticationInput) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			const backendName = "native"
			const toolName = "reconcile_control_plane_authentication_config"
			arguments := map[string]any{"commitSha": input.CommitSHA, "apply": input.Apply}
			if input.PlanHash != "" {
				arguments["planHash"] = input.PlanHash
			}
			value, err := s.moduleRegistry().call(ctx, backendName, func(session *mcp.ClientSession) (any, error) {
				return session.CallTool(ctx, &mcp.CallToolParams{Name: toolName, Arguments: arguments})
			})
			if err != nil {
				return nil, nil, err
			}
			return value.(*mcp.CallToolResult), nil, nil
		})
	mcp.AddTool(ms, &mcp.Tool{Annotations: toolAnnotations("platform_kubectl_exec"), Name: "platform_kubectl_exec", Description: "Execute one kubectl command on a reviewed clusterRef (default self/re8ch) with an argv string array; existing clients can select a reviewed binding using --context from byoc_connection_list. Requires verified platform administrator membership. Commands may change cluster state; inspect the exact argv and plan material writes first. Returns the backend result and audit reference.", InputSchema: json.RawMessage(`{"type":"object","properties":{"argv":{"type":"array","minItems":1,"items":{"type":"string"},"description":"kubectl arguments; --context=<reviewed clusterRef> selects a binding for argv-only clients"},"timeout":{"type":"integer","minimum":1,"maximum":3600,"description":"Execution timeout in seconds; defaults to 600"},"clusterRef":{"type":"string","description":"Reviewed callable clusterRef from platform_cluster_bindings_list; omission preserves the existing self cluster."}},"required":["argv"],"additionalProperties":false}`)},
		func(ctx context.Context, _ *mcp.CallToolRequest, input platformKubectlInput) (*mcp.CallToolResult, any, error) {
			if _, err := platformIdentity(ctx); err != nil {
				return nil, nil, err
			}
			if len(input.Argv) == 0 {
				return nil, nil, errors.New("kubectl argv is required")
			}
			if input.Timeout == 0 {
				input.Timeout = platformKubectlDefaultTimeout
			}
			if input.Timeout < 1 || input.Timeout > 3600 {
				return nil, nil, errors.New("kubectl timeout must be between 1 and 3600 seconds")
			}
			ref, argv, err := platformKubectlSelection(input)
			if err != nil {
				return nil, nil, err
			}
			arguments, err := platformClusterArguments(ctx, s, ref, map[string]any{"argv": argv, "timeout": input.Timeout})
			if err != nil {
				return nil, nil, err
			}
			result, err := callNativePlatformTool(ctx, s, "kubectl.exec", arguments)
			return result, nil, err
		})
}
