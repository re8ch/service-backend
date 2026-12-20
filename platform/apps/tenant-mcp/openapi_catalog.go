package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"mime"
	"net/http"
	"regexp"
	"strings"
	"time"

	"github.com/google/jsonschema-go/jsonschema"
	"github.com/modelcontextprotocol/go-sdk/mcp"
)

type catalogOperation struct {
	input                            *jsonschema.Resolved
	Method, Owner, ToolRef, Audience string
	Scopes                           []string
}

var catalogOrigin = regexp.MustCompile(`^https://(api|[a-z0-9][a-z0-9-]*\.service)\.re8ch\.com$`)
var catalogPath = regexp.MustCompile(`^(/[a-zA-Z0-9_-]+)+$`)

// Only the PostgreSQL projection may select the direct HTTP dispatcher. A
// serialized MCP definition cannot set the unexported operation field.
func (s *server) openAPICatalog(ctx context.Context, tenant string) ([]mcpCatalogEntry, error) {
	var installed bool
	if err := s.catalogAuthority.QueryRowContext(ctx, "SELECT to_regprocedure('bifurcate_api.active_openapi_operations(text)') IS NOT NULL").Scan(&installed); err != nil || !installed {
		return nil, err
	}
	rows, err := s.catalogAuthority.QueryContext(ctx, `SELECT binding_ref,revision_ref,owner_org_ref,tool_ref,audience,scopes,operation_id,method,path,description,input_schema,definition_sha256 FROM bifurcate_api.active_openapi_operations($1)`, tenant)
	if err != nil {
		return nil, err
	}
	defer rows.Close()
	var out []mcpCatalogEntry
	for rows.Next() {
		var op catalogOperation
		var binding, revision, name, path, description, digest string
		var scopes, schema []byte
		if err := rows.Scan(&binding, &revision, &op.Owner, &op.ToolRef, &op.Audience, &scopes, &name, &op.Method, &path, &description, &schema, &digest); err != nil {
			return nil, err
		}
		var input map[string]any
		if !catalogOrigin.MatchString(op.Audience) || !catalogPath.MatchString(path) || !mcpToolName.MatchString(name) || !invocationRef.MatchString(op.ToolRef) || (op.Method != "post" && op.Method != "get") || json.Unmarshal(scopes, &op.Scopes) != nil || len(op.Scopes) == 0 || len(op.Scopes) > 16 || json.Unmarshal(schema, &input) != nil || input["type"] != "object" {
			continue
		}
		// The MCP SDK panics on a schema it cannot compile. Reject invalid
		// documents before modifying any running session.
		var checked jsonschema.Schema
		if json.Unmarshal(schema, &checked) != nil {
			continue
		}
		if op.input, err = checked.Resolve(nil); err != nil {
			continue
		}
		valid := true
		for _, scope := range op.Scopes {
			if !invocationScope.MatchString(scope) {
				valid = false
			}
		}
		if !valid {
			continue
		}
		d := mcpCatalogDefinition{Class: "integration.openapi.v1", ServiceName: name, Endpoint: op.Audience + path, Protocol: op.Method, BindingRef: binding, AudienceOrgRefs: []string{tenant}, Tools: []mcpCatalogTool{{Name: "oas_" + name, Description: description, InputSchema: input}}}
		out = append(out, mcpCatalogEntry{operation: &op, Definition: d, DefinitionSHA256: digest, Revision: revision, State: "active"})
	}
	return out, rows.Err()
}

func (s *server) invokeCatalogHTTP(ctx context.Context, entry mcpCatalogEntry, args map[string]any) (*mcp.CallToolResult, error) {
	caller, err := identityFrom(ctx)
	denied := errors.New("Catalog HTTP invocation denied")
	op := entry.operation
	if err != nil || op == nil || caller.Service || caller.Token == "" || caller.Subject == "" || caller.OrganizationRef != caller.Tenant || !containsString(entry.Definition.AudienceOrgRefs, caller.Tenant) {
		return nil, denied
	}
	ctx, cancel := context.WithTimeout(ctx, 30*time.Second)
	defer cancel()
	var body io.Reader
	if op.Method == "post" {
		raw, err := json.Marshal(args)
		if err != nil || len(raw) > 1<<20 {
			return nil, denied
		}
		body = bytes.NewReader(raw)
	} else if op.Method != "get" || len(args) != 0 {
		return nil, denied
	}
	req, err := http.NewRequestWithContext(ctx, strings.ToUpper(op.Method), entry.Definition.Endpoint, body)
	if err != nil {
		return nil, denied
	}
	issued, err := s.issueInvocationToken(ctx, invocationTokenRequest{Subject: caller.Subject, SubjectToken: caller.Token, ActiveOrgRef: caller.Tenant, ToolRef: op.ToolRef, BindingRef: entry.Definition.BindingRef, Audience: op.Audience, Scopes: op.Scopes, MaxTTL: invocationTokenMaxTTL})
	if err != nil || issued.Token == "" || issued.claims.OwnerOrgRef != op.Owner || !audienceContains(issued.claims.Audience, op.Audience) {
		return nil, denied
	}
	if operation, local := modelOperations[entry.Definition.ServiceName]; local && op.Audience == modelAudience {
		if !operation.matches(entry) || op.input == nil || op.input.Validate(args) != nil {
			return nil, denied
		}
		// Keep the authenticated role in process. The downscoped JWT authorizes
		// the installation but does not carry the tenant membership role.
		value, err := s.callModelGateway(ctx, caller, entry.Definition.ServiceName, args)
		if err != nil {
			return nil, err
		}
		raw, err := json.Marshal(value)
		if err != nil {
			return nil, denied
		}
		return s.catalogHTTPResult(caller, entry, issued, raw)
	}
	req.Header.Set("Authorization", "Bearer "+issued.Token)
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	client := http.Client{Transport: s.catalogHTTPTransport, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	resp, err := client.Do(req)
	if err != nil {
		return nil, errors.New("Catalog provider unavailable")
	}
	defer resp.Body.Close()
	typ, _, _ := mime.ParseMediaType(resp.Header.Get("Content-Type"))
	if resp.StatusCode < 200 || resp.StatusCode >= 300 || typ != "application/json" {
		return nil, errors.New("Catalog provider rejected operation")
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, (1<<20)+1))
	if err != nil {
		return nil, errors.New("invalid Catalog provider response")
	}
	return s.catalogHTTPResult(caller, entry, issued, raw)
}

func (s *server) catalogHTTPResult(caller identity, entry mcpCatalogEntry, issued issuedInvocationToken, raw []byte) (*mcp.CallToolResult, error) {
	if len(raw) > 1<<20 || !json.Valid(raw) || bytes.Contains(raw, []byte(issued.Token)) || bytes.Contains(raw, []byte(caller.Token)) {
		return nil, errors.New("invalid Catalog provider response")
	}
	if err := s.recordEightiRead(caller.Tenant, entry, raw); err != nil {
		return nil, err
	}
	return &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: string(raw)}}}, nil
}
