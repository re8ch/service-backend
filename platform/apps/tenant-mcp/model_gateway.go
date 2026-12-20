package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"os"
	"regexp"
	"slices"
	"sort"
	"strings"
	"time"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const modelGatewayCapability = "ai.model-gateway.v1"
const modelGatewayMaxInput = 32768
const modelGatewayMaxResponse = 262144

// This is credential location plus a reviewed safety ceiling, not a key/team
// provisioning system. LiteLLM remains the model and budget authority.
type modelGatewayBinding struct {
	AccessRef string
	Models    []string
}

var modelGatewayCredentialRef = regexp.MustCompile(`^credential://litellm/([a-z0-9][a-z0-9._-]*)/([a-f0-9]{32})$`)
var modelGatewayCredentialMaterial = credentialMaterial

func tenantModelGatewayBindings(ctx context.Context, tenant string) ([]modelGatewayBinding, error) {
	result, err := controlRequest(ctx, tenant, "/v1/services")
	if err != nil {
		return nil, err
	}
	var matches []modelGatewayBinding
	for _, raw := range slice(result["items"]) {
		instance := object(raw)
		meta, spec, status := object(instance["metadata"]), object(instance["spec"]), object(instance["status"])
		if asString(spec, "tenantRef") != tenant || asString(spec, "serviceClass") != modelGatewayCapability || status["phase"] != "Ready" {
			continue
		}
		if generation, ok := meta["generation"]; ok && status["observedGeneration"] != generation {
			continue
		}
		access := object(status["access"])
		matches = append(matches, modelGatewayBinding{AccessRef: asString(access, "accessRef"), Models: stringSlice(access["models"])})
	}
	// An overlapping alias must never select a key by service list order.
	owners := map[string]int{}
	for _, binding := range matches {
		ref := modelGatewayCredentialRef.FindStringSubmatch(binding.AccessRef)
		if ref == nil || ref[1] != tenant || len(binding.Models) == 0 || len(binding.Models) > 100 {
			return nil, errors.New("tenant model gateway binding is not configured")
		}
		seen := map[string]bool{}
		for _, model := range binding.Models {
			if strings.TrimSpace(model) != model || model == "" || len(model) > 200 || model == "*" || seen[model] {
				return nil, errors.New("tenant model gateway binding is invalid")
			}
			seen[model] = true
			owners[model]++
		}

	}
	var unique []modelGatewayBinding
	for _, binding := range matches {
		models := binding.Models[:0]
		for _, model := range binding.Models {
			if owners[model] == 1 {
				models = append(models, model)
			}
		}
		if len(models) > 0 {
			binding.Models = models
			unique = append(unique, binding)
		}
	}
	if len(unique) == 0 {
		return nil, errors.New("no unambiguous Ready tenant model gateway binding")
	}
	return unique, nil
}

func stringSlice(value any) []string {
	values := slice(value)
	result := make([]string, 0, len(values))
	for _, value := range values {
		text, ok := value.(string)
		if !ok {
			return nil
		}
		result = append(result, text)
	}
	return result
}

func modelGatewayBase() (string, error) {
	base := strings.TrimRight(os.Getenv("LITELLM_GATEWAY_URL"), "/")
	if base == "" {
		base = "https://litellm.service.re8ch.com/v1"
	}
	parsed, err := url.Parse(base)
	if err != nil || parsed.Hostname() == "" || parsed.User != nil || parsed.RawQuery != "" || parsed.Fragment != "" || (parsed.Path != "" && parsed.Path != "/v1") {
		return "", errors.New("model gateway URL is not configured")
	}
	// A fixed internal Kubernetes service may use HTTP. All other destinations
	// require TLS; callers can never choose the endpoint.
	internal := parsed.Scheme == "http" && strings.HasSuffix(parsed.Hostname(), ".svc.cluster.local")
	if parsed.Scheme != "https" && !internal {
		return "", errors.New("model gateway URL requires HTTPS or an internal service")
	}
	if parsed.Path == "" {
		base += "/v1"
	}
	return base, nil
}

func modelGatewayConfigured(ctx context.Context, tenant string) bool {
	_, err := tenantModelGatewayBindings(ctx, tenant)
	return err == nil
}

func (s *server) registerModelGatewayTools(ms *mcp.Server) {
	definitions, err := legacyDefinitions()
	if err != nil {
		panic(err)
	}
	for _, name := range []string{"model_gateway_catalog", "model_gateway_chat"} {
		definition := definitions[name]
		if definition.Name == "" {
			panic("missing tenant schema: " + name)
		}
		mcp.AddTool(ms, &mcp.Tool{Name: name, Description: definition.Description, InputSchema: definition.InputSchema, Annotations: toolAnnotations(name)},
			func(ctx context.Context, _ *mcp.CallToolRequest, args map[string]any) (*mcp.CallToolResult, any, error) {
				id, err := identityFrom(ctx)
				if err != nil {
					return nil, nil, err
				}
				result, err := s.callModelGateway(ctx, id, name, args)
				if failure := modelGatewayFailureResult(err); failure != nil {
					var upstream *modelGatewayFailure
					if errors.As(err, &upstream) {
						captureToolFailure(ctx, upstream.OperationID, name, upstream.Category, upstream.Stage)
					}
					return failure, nil, nil
				}
				return nil, result, err
			})
	}
}

// Upstream failures are tool results, not caller argument errors. Provider
// response bodies and transport errors can contain secrets and never leave here.
type modelGatewayFailure struct {
	ProviderCode       string `json:"providerCode,omitempty"`
	ProviderType       string `json:"providerType,omitempty"`
	ProviderParameter  string `json:"providerParameter,omitempty"`
	UpstreamRequestID  string `json:"upstreamRequestID,omitempty"`
	Status             int    `json:"upstreamStatus,omitempty"`
	Category           string `json:"category"`
	Stage              string `json:"stage"`
	Outcome            string `json:"outcome"`
	RetrySafe          bool   `json:"retrySafe"`
	QuotaMaybeConsumed bool   `json:"quotaMaybeConsumed"`
	OperationID        string `json:"operationId"`
}

func (f *modelGatewayFailure) Error() string {
	return "model gateway upstream failure; no automatic retry"
}
func gatewayFailure(ctx context.Context, status int, category, outcome string, quota bool) *modelGatewayFailure {
	id := "op_" + newRef()
	if state := diagnosticState(ctx); state != nil {
		id = state.operationID
	}
	return &modelGatewayFailure{Status: status, Category: category, Stage: "model_gateway.upstream", Outcome: outcome, QuotaMaybeConsumed: quota, OperationID: id}
}

// Decode only bounded, exact allowlisted vendor enum values. Never return
// error.message, arbitrary code/param strings, or the raw provider response.
func readModelGatewayError(response *http.Response, failure *modelGatewayFailure) {
	requestID := response.Header.Get("X-Request-ID")
	if modelGatewayRequestID.MatchString(requestID) {
		failure.UpstreamRequestID = requestID
	}
	raw, err := io.ReadAll(io.LimitReader(response.Body, 8193))
	if err != nil || len(raw) > 8192 {
		return
	}
	var body struct {
		Error struct {
			Code      any    `json:"code"`
			Type      string `json:"type"`
			Parameter string `json:"param"`
		} `json:"error"`
	}
	if json.Unmarshal(raw, &body) != nil {
		return
	}
	if code, ok := body.Error.Code.(string); ok {
		switch code {
		case "insufficient_quota", "model_not_found", "rate_limit_exceeded", "invalid_api_key", "context_length_exceeded", "budget_exceeded":
			failure.ProviderCode = code
		}
	}
	switch body.Error.Type {
	case "invalid_request_error", "authentication_error", "permission_error", "not_found_error", "rate_limit_error", "server_error", "budget_exceeded", "insufficient_quota":
		failure.ProviderType = body.Error.Type
	}
	switch body.Error.Parameter {
	case "model", "messages", "max_tokens", "stream", "n":
		failure.ProviderParameter = body.Error.Parameter
	}
}

var modelGatewayRequestID = regexp.MustCompile(`^(?:req_[A-Za-z0-9]{8,64}|[A-Fa-f0-9]{16,64}|[A-Fa-f0-9]{8}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{4}-[A-Fa-f0-9]{12})$`)

func modelGatewayFailureResult(err error) *mcp.CallToolResult {
	var failure *modelGatewayFailure
	if !errors.As(err, &failure) {
		return nil
	}
	value := map[string]any{"error": failure}
	raw, _ := json.Marshal(value)
	return &mcp.CallToolResult{IsError: true, StructuredContent: value, Content: []mcp.Content{&mcp.TextContent{Text: string(raw)}}}
}

type modelGatewayClient struct {
	base, token string
	http        *http.Client
}

func newModelGatewayClient(ctx context.Context, tenant string, binding modelGatewayBinding) (*modelGatewayClient, error) {
	provider, material, err := modelGatewayCredentialMaterial(ctx, tenant, binding.AccessRef)
	if err != nil || provider != "litellm" || material["key"] == "" {
		return nil, errors.New("tenant model gateway credential is not configured")
	}
	base, err := modelGatewayBase()
	if err != nil {
		return nil, err
	}
	client := &http.Client{Transport: tracedInfrastructureTransport(nil, base, "model_gateway.upstream"), Timeout: 45 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return errors.New("redirect denied") }}
	return &modelGatewayClient{base: base, token: material["key"], http: client}, nil
}

func (c *modelGatewayClient) request(ctx context.Context, method, path string, payload any) (map[string]any, error) {
	var body io.Reader
	if payload != nil {
		raw, err := json.Marshal(payload)
		if err != nil {
			return nil, errors.New("invalid model gateway payload")
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.base+path, body)
	if err != nil {
		return nil, errors.New("invalid model gateway endpoint")
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Content-Type", "application/json")
	response, err := c.http.Do(req)
	if err != nil {
		category := "upstream_transport"
		var timeout interface{ Timeout() bool }
		if errors.As(err, &timeout) && timeout.Timeout() {
			category = "upstream_timeout"
		}
		return nil, gatewayFailure(ctx, 0, category, "unknown", method == http.MethodPost)
	}
	defer response.Body.Close()
	if response.StatusCode != http.StatusOK {
		failure := gatewayFailure(ctx, response.StatusCode, "upstream_http", "upstream_error", method == http.MethodPost)
		readModelGatewayError(response, failure)
		return nil, failure
	}
	raw, err := io.ReadAll(io.LimitReader(response.Body, modelGatewayMaxResponse+1))
	if err != nil || len(raw) > modelGatewayMaxResponse {
		return nil, gatewayFailure(ctx, response.StatusCode, "upstream_response", "unknown", method == http.MethodPost)
	}
	var result map[string]any
	if json.Unmarshal(raw, &result) != nil {
		return nil, gatewayFailure(ctx, response.StatusCode, "upstream_response", "unknown", method == http.MethodPost)
	}
	return result, nil
}

func modelGatewayPayload(args map[string]any, binding modelGatewayBinding) (map[string]any, error) {
	for key := range args {
		if key != "model" && key != "messages" && key != "max_output_tokens" {
			return nil, errors.New("unsupported model gateway argument")
		}
	}
	model := asString(args, "model")
	allowed := false
	for _, candidate := range binding.Models {
		if model == candidate {
			allowed = true
		}
	}
	if !allowed {
		return nil, errors.New("model is outside the reviewed tenant safety ceiling")
	}
	messages, ok := args["messages"].([]any)
	if !ok || len(messages) < 1 || len(messages) > 16 {
		return nil, errors.New("messages must contain 1 to 16 text messages")
	}
	total := 0
	hasUser := false
	for _, raw := range messages {
		message, ok := raw.(map[string]any)
		if !ok || len(message) != 2 {
			return nil, errors.New("messages require only role and content")
		}
		role, rok := message["role"].(string)
		content, cok := message["content"].(string)
		if !rok || !cok || strings.TrimSpace(content) == "" || (role != "system" && role != "user" && role != "assistant") {
			return nil, errors.New("messages require a supported role and nonempty text")
		}
		hasUser = hasUser || role == "user"
		total += len(content)
	}
	if !hasUser || total > modelGatewayMaxInput {
		return nil, errors.New("a user message and at most 32768 content bytes are required")
	}
	maxTokens := float64(1200)
	if raw, exists := args["max_output_tokens"]; exists {
		var ok bool
		maxTokens, ok = raw.(float64)
		if !ok {
			return nil, errors.New("max_output_tokens must be an integer between 1 and 2048")
		}
	}
	if maxTokens < 1 || maxTokens > 2048 || maxTokens != float64(int(maxTokens)) {
		return nil, errors.New("max_output_tokens must be an integer between 1 and 2048")
	}
	return map[string]any{"model": model, "messages": messages, "max_tokens": int(maxTokens), "stream": false, "n": 1}, nil
}

func modelGatewayCompletion(result map[string]any) (map[string]any, error) {
	choices := slice(result["choices"])
	if len(choices) != 1 {
		return nil, errors.New("model gateway returned unexpected choices")
	}
	choice := object(choices[0])
	message := object(choice["message"])
	model, modelOK := result["model"].(string)
	content, contentOK := message["content"].(string)
	finish := asString(choice, "finish_reason")
	if !modelOK || model == "" || !contentOK || finish != "stop" || message["tool_calls"] != nil || message["function_call"] != nil {
		return nil, errors.New("model gateway completion incomplete or not plain text; no automatic retry")
	}
	usage := map[string]any{}
	for _, key := range []string{"prompt_tokens", "completion_tokens", "total_tokens"} {
		if value, ok := object(result["usage"])[key].(float64); ok && value >= 0 && value == float64(int64(value)) {
			usage[key] = value
		}
	}
	return map[string]any{"model": model, "content": content, "finishReason": finish, "usage": usage, "synthetic": true, "browserExecuted": false}, nil
}

func (s *server) callModelGateway(ctx context.Context, id identity, name string, args map[string]any) (any, error) {
	if id.Service || id.Subject == "" || id.Tenant == "" {
		return nil, errors.New("an authenticated tenant member is required")
	}
	if err := requireGrantedConsumable(ctx, id, modelGatewayCapability); err != nil {
		return nil, err
	}
	bindings, err := tenantModelGatewayBindings(ctx, id.Tenant)
	if err != nil {
		return nil, err
	}
	switch name {
	case "model_gateway_catalog":
		if len(args) != 0 {
			return nil, errors.New("model catalog takes no arguments")
		}
		models := []string{}
		for _, binding := range bindings {
			client, err := newModelGatewayClient(ctx, id.Tenant, binding)
			if err != nil {
				return nil, err
			}
			result, err := client.request(ctx, http.MethodGet, "/models", nil)
			if err != nil {
				return nil, err
			}
			data, ok := result["data"].([]any)
			if !ok {
				return nil, gatewayFailure(ctx, http.StatusOK, "upstream_response", "unknown", false)
			}
			native := map[string]bool{}
			for _, item := range data {
				native[asString(object(item), "id")] = true
			}

			for _, model := range binding.Models {
				if native[model] {
					models = append(models, model)
				}
			}
		}
		sort.Strings(models)
		return map[string]any{"tenantRef": id.Tenant, "models": models, "budgetAuthority": "LiteLLM virtual key and team", "maxInputBytes": modelGatewayMaxInput, "maxOutputTokens": 2048, "streaming": false, "catalogScope": "listed-and-authorized", "inferenceVerified": false}, nil
	case "model_gateway_chat":
		var binding modelGatewayBinding
		for _, candidate := range bindings {
			if slices.Contains(candidate.Models, asString(args, "model")) {
				binding = candidate
				break
			}
		}
		payload, err := modelGatewayPayload(args, binding)
		if err != nil {
			return nil, err
		}
		client, err := newModelGatewayClient(ctx, id.Tenant, binding)
		if err != nil {
			return nil, err
		}
		result, err := client.request(ctx, http.MethodPost, "/chat/completions", payload)
		if err != nil {
			return nil, err
		}
		completion, err := modelGatewayCompletion(result)
		if err != nil {
			return nil, gatewayFailure(ctx, http.StatusOK, "upstream_response", "unknown", true)
		}
		return completion, nil
	default:
		return nil, errors.New("unknown model gateway operation")
	}
}
