package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"os"
	"regexp"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/getsentry/sentry-go"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

const conformanceRuntimeOrigin = "http://re8ch-cloud-platform.ai-operations.svc.cluster.local:19443"

var conformanceReadClient = &http.Client{Transport: conformanceDirectTransport(), Timeout: 30 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return errors.New("redirect denied") }}

func conformanceDirectTransport() http.RoundTripper {
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.Proxy = nil
	return transport
}

type conformanceReadInput struct {
	IdempotencyKey string `json:"idempotencyKey"`
}

func conformanceEnabled() bool { return os.Getenv("CONFORMANCE_READ_INTAKE_ENABLED") == "true" }
func conformanceProvider(ctx context.Context, id identity, action, operationID string) (value map[string]any, providerErr error) {
	ctx, finish := diagnosticPhase(ctx, "conformance.runtime.http")
	defer func() { finish(providerErr) }()
	raw, _ := json.Marshal(map[string]string{"action": action, "operationId": operationID})
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, conformanceRuntimeOrigin+"/v1/gitops/conformance-read-runtime", bytes.NewReader(raw))
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+id.Token)
	req.Header.Set("Content-Type", "application/json")
	client := *conformanceReadClient
	base := client.Transport
	if base == nil {
		base = http.DefaultTransport
	}
	client.Transport = tracedInfrastructureTransport(base, conformanceRuntimeOrigin, "conformance.runtime.http")
	resp, err := client.Do(req)
	if err != nil {
		return nil, errors.New("conformance runtime observation unavailable")
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return nil, errors.New("conformance runtime did not confirm observation")
	}
	d := json.NewDecoder(io.LimitReader(resp.Body, 64<<10))
	d.UseNumber()
	if d.Decode(&value) != nil {
		return nil, errors.New("invalid conformance runtime observation")
	}
	var extra any
	if d.Decode(&extra) != io.EOF {
		return nil, errors.New("invalid conformance runtime observation")
	}
	return value, nil
}

// Kubernetes' reviewed Target schema uses integer numeric fields. Reject a
// non-canonical floating/exponent representation rather than hash a rounded
// value differently from the Python controller/runtime.
func conformanceSpecNumbers(v any) bool {
	switch n := v.(type) {
	case json.Number:
		if !regexp.MustCompile(`^-?(0|[1-9][0-9]*)$`).MatchString(string(n)) {
			return false
		}
		_, err := n.Int64()
		return err == nil
	case float32, float64:
		return false
	case map[string]any:
		for _, child := range n {
			if !conformanceSpecNumbers(child) {
				return false
			}
		}
	case []any:
		for _, child := range n {
			if !conformanceSpecNumbers(child) {
				return false
			}
		}
	}
	return true
}
func conformanceTargetMatches(value map[string]any, command operationCommand) bool {
	m := object(value["metadata"])
	spec := object(value["spec"])
	generation, _ := strconv.ParseInt(asStringNumber(m["generation"]), 10, 64)
	hash, err := canonicalHash(spec)
	operations := object(spec["operations"])
	reads, _ := canonicalJSON(operations["readOperationIds"])
	mutations, _ := canonicalJSON(operations["mutationOperationIds"])
	_, hasAuth := spec["authSecretRef"]
	_, hasCanary := spec["canary"]
	hosts, _ := canonicalJSON(object(spec["network"])["allowedHosts"])
	publication := conformancePublication{asString(spec, "repository"), asString(spec, "commit"), asString(spec, "branch"), asString(spec, "imageDigest"), asString(object(spec["schema"]), "sha256"), asString(object(spec["github"]), "installationId")}
	return err == nil && conformanceSpecNumbers(spec) && asString(value, "apiVersion") == "conformance.re8ch.com/v1alpha1" && asString(value, "kind") == "APIConformanceTarget" &&
		asString(m, "name") == conformanceReadTarget && asString(m, "namespace") == "api-conformance-system" &&
		asString(m, "uid") == command.Precondition.UID && generation == command.Precondition.Generation && hash == command.Conformance.TargetSpecSHA256 &&
		publication == expectedConformancePublication() && !hasAuth && !hasCanary && asString(spec, "baseUrl") == "https://api.re8ch.com/auth" && asString(object(spec["schema"]), "url") == "https://api.re8ch.com/auth/v2/openapi.yaml" && string(hosts) == `["api.re8ch.com"]` && spec["suspend"] == false && operations["allowGeneratedMutations"] == false &&
		string(reads) == `["listUsers","listOrganizations"]` && string(mutations) == `[]`
}
func asStringNumber(v any) string {
	switch n := v.(type) {
	case json.Number:
		return string(n)
	case int64:
		return strconv.FormatInt(n, 10)
	case int:
		return strconv.Itoa(n)
	case float64:
		if n == float64(int64(n)) {
			return strconv.FormatInt(int64(n), 10)
		}
	}
	return ""
}
func (s *server) conformanceJournal() (operationJournal, error) {
	if !conformanceEnabled() || s.ledger == nil || !s.ledger.postgres() {
		return operationJournal{}, errors.New("conformance PG intake unavailable")
	}
	return operationJournal{db: s.ledger.db}, nil
}
func validateConformanceInput(in conformanceReadInput) error {
	if !utf8.ValidString(in.IdempotencyKey) || utf8.RuneCountInString(in.IdempotencyKey) < 8 || utf8.RuneCountInString(in.IdempotencyKey) > 128 || strings.ContainsRune(in.IdempotencyKey, 0) {
		return errors.New("invalid operation idempotency key")
	}
	return nil
}
func conformanceCommandFromTarget(value map[string]any) (operationCommand, string, error) {
	m := object(value["metadata"])
	generation, _ := strconv.ParseInt(asStringNumber(m["generation"]), 10, 64)
	hash, err := canonicalHash(object(value["spec"]))
	if err != nil {
		return operationCommand{}, "", err
	}
	c := operationCommand{Version: 2, Action: conformanceReadAction, ResourceRef: conformanceReadResource, ServiceClass: conformanceReadClass, Parameters: map[string]any{}, Precondition: operationPrecondition{asString(m, "uid"), generation}, Conformance: &conformanceReadCommand{"platform", "re8ch", conformanceReadTarget, hash, expectedConformancePublication()}}
	c, _, _, err = normalizeOperationCommand("admin", c)
	rv := asString(m, "resourceVersion")
	if err != nil || !conformanceRV.MatchString(rv) || !conformanceTargetMatches(value, c) {
		return c, "", errors.New("fixed target authority does not match reviewed read profile")
	}
	return c, rv, nil
}
func (s *server) requestConformanceRead(ctx context.Context, in conformanceReadInput) (map[string]any, error) {
	id, err := conformanceAdmin(ctx)
	if err != nil {
		return nil, err
	}
	j, err := s.conformanceJournal()
	if err != nil {
		return nil, err
	}
	if err = validateConformanceInput(in); err != nil {
		return nil, err
	}
	receipt, command, replay, err := j.existingConformanceRead(ctx, in.IdempotencyKey)
	if err != nil {
		return nil, err
	}
	if !replay {
		observed, readErr := conformanceProvider(ctx, id, "target", "")
		if readErr != nil {
			return nil, readErr
		}
		var rv string
		command, rv, err = conformanceCommandFromTarget(object(observed["target"]))
		if err != nil {
			return nil, err
		}
		receipt, replay, err = j.admitObserved(ctx, in.IdempotencyKey, command, rv)
		if errors.Is(err, errJournalConflict) {
			var found bool
			receipt, command, found, err = j.existingConformanceRead(ctx, in.IdempotencyKey)
			if err == nil && !found {
				err = errJournalConflict
			}
			replay = found
		}
		if err != nil {
			return nil, err
		}
	}
	if span := sentry.SpanFromContext(ctx); span != nil {
		span.SetTag("backend_operation_id", receipt.OperationID)
	}
	name, _ := conformanceRunName(receipt.OperationID)
	response := func(r operationReceipt) map[string]any {
		return map[string]any{"operation": r, "replay": replay, "runRef": "apiconformance://api-conformance-system/" + name, "runAccepted": r.State == "Succeeded", "verificationScope": "immutable-run-acceptance", "businessVerified": false}
	}
	if receipt.State == "Succeeded" || receipt.State == "Failed" {
		return response(receipt), nil
	}
	lease, err := j.claimConformanceRead(ctx, receipt.OperationID, 180*time.Second)
	if errors.Is(err, errJournalLease) {
		return response(receipt), nil
	}
	if err != nil {
		return nil, err
	}
	receipt = lease.Receipt
	unknown := func() (map[string]any, error) {
		if err := j.outcome(ctx, lease, "ReconciliationRequired", "EFFECT_UNKNOWN"); err != nil {
			return nil, err
		}
		receipt.State = "ReconciliationRequired"
		return response(receipt), nil
	}
	if lease.Mode == "Execute" {
		// Intake persists intent first; actual target authority is then observed
		// before preparing the dispatch. The runtime repeats this read before POST.
		target, readErr := conformanceProvider(ctx, id, "target", receipt.OperationID)
		if readErr != nil {
			return unknown()
		}
		if !conformanceTargetMatches(object(target["target"]), lease.Command) {
			if err = j.outcome(ctx, lease, "Failed", "PRECONDITION_FAILED"); err != nil {
				return nil, err
			}
			receipt.State = "Failed"
			return response(receipt), nil
		}
		if err = j.stage(ctx, lease, "DISPATCHING"); err != nil {
			return nil, err
		}
		// Its response cannot complete the journal. Even an error is followed by a
		// fresh fixed provider GET; an uncertain absent Run never authorizes retry.
		_, _ = conformanceProvider(ctx, id, "effect", receipt.OperationID)
	} else if err = j.stage(ctx, lease, "OBSERVING"); err != nil {
		return nil, err
	}
	observed, err := conformanceProvider(ctx, id, "observe", receipt.OperationID)
	if err != nil {
		return unknown()
	}
	receipt, err = j.confirmConformanceAccepted(ctx, lease, object(observed["run"]))
	if err != nil {
		if errors.Is(err, errJournalLease) {
			return nil, err
		}
		return unknown()
	}
	return response(receipt), nil
}
func decodeConformanceHTTP(r *http.Request, out any) error {
	raw, err := io.ReadAll(io.LimitReader(r.Body, 4097))
	if err != nil || len(raw) > 4096 {
		return errors.New("invalid conformance request size")
	}
	d := json.NewDecoder(bytes.NewReader(raw))
	d.DisallowUnknownFields()
	if err := d.Decode(out); err != nil {
		return errors.New("invalid conformance request")
	}
	var extra any
	if d.Decode(&extra) != io.EOF {
		return errors.New("invalid conformance request")
	}
	return nil
}
func (s *server) conformanceReadHTTP(w http.ResponseWriter, r *http.Request) {
	if !conformanceEnabled() {
		writeJSON(w, 503, map[string]string{"error": "conformance_read_intake_disabled"})
		return
	}
	if !strings.HasPrefix(r.Header.Get("Authorization"), "Bearer ") {
		writeJSON(w, 401, map[string]string{"error": "unauthenticated"})
		return
	}
	id, err := s.authenticate(r.Context(), strings.TrimPrefix(r.Header.Get("Authorization"), "Bearer "), r.Header.Get("X-RE8CH-Tenant"))
	if err != nil {
		writeJSON(w, 401, map[string]string{"error": "unauthenticated"})
		return
	}
	ctx := context.WithValue(r.Context(), identityKey{}, id)
	if _, err = conformanceAdmin(ctx); err != nil {
		writeJSON(w, 403, map[string]string{"error": "platform_admin_scope_required"})
		return
	}
	if r.URL.Path == "/internal/conformance-read/authorize" {
		writeJSON(w, 200, map[string]any{"profile": conformanceReadProfile, "scopeKind": "platform", "tenantRef": "admin", "clusterRef": "re8ch", "targetRef": conformanceReadTarget})
		return
	}
	var value map[string]any
	if r.URL.Path == "/platform/conformance/read-requests" {
		var in conformanceReadInput
		if decodeConformanceHTTP(r, &in) != nil {
			writeJSON(w, 400, map[string]string{"error": "invalid_request"})
			return
		}
		if err = validateConformanceInput(in); err != nil {
			writeJSON(w, 400, map[string]string{"error": "invalid_request"})
			return
		}
		value, err = s.requestConformanceRead(ctx, in)
	} else {
		operationID := r.PathValue("operationID")
		if _, err = conformanceRunName(operationID); err != nil {
			writeJSON(w, 400, map[string]string{"error": "invalid_request"})
			return
		}
		if r.Method == http.MethodPost {
			var empty struct{}
			if decodeConformanceHTTP(r, &empty) != nil {
				writeJSON(w, 400, map[string]string{"error": "invalid_request"})
				return
			}
		}
		var j operationJournal
		j, err = s.conformanceJournal()
		if err == nil {
			value, err = j.conformanceRuntimeGrant(ctx, operationID, r.Method == http.MethodPost)
		}
	}
	if err != nil {
		code := 503
		if errors.Is(err, errJournalConflict) {
			code = 409
		}
		writeJSON(w, code, map[string]string{"error": "conformance_request_unconfirmed"})
		return
	}
	writeJSON(w, 200, value)
}
func (s *server) registerConformanceReadTool(ms *mcp.Server) {
	mcp.AddTool(ms, &mcp.Tool{Name: "platform_conformance_read_request", Annotations: toolAnnotations("platform_conformance_read_request"), InputSchema: json.RawMessage(`{"type":"object","properties":{"idempotencyKey":{"type":"string","minLength":8,"maxLength":128}},"required":["idempotencyKey"],"additionalProperties":false}`), Description: "Request one durable fixed Identity public-denial read conformance Run. Requires a verified active Admin organization and platform Admin grant. Same idempotency key replays the original operation; Run acceptance does not mean passing tests. Disabled until the reviewed PG migration and runtime callback are delivered."}, func(ctx context.Context, _ *mcp.CallToolRequest, in conformanceReadInput) (*mcp.CallToolResult, any, error) {
		out, err := s.requestConformanceRead(ctx, in)
		return nil, out, err
	})
}
