package main

import (
	"context"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func TestCatalogEpochDescribesStaticSchemasWithoutMutatingServerTools(t *testing.T) {
	tool := &mcp.Tool{Name: "oauth_application_register", InputSchema: map[string]any{"type": "object"}}
	result := &mcp.ListToolsResult{Tools: []*mcp.Tool{tool}, Meta: mcp.Meta{"existing": "preserved"}}
	invoke := catalogEpochMiddleware(func(context.Context, string, mcp.Request) (mcp.Result, error) { return result, nil })
	first, err := invoke(context.Background(), "tools/list", nil)
	if err != nil {
		t.Fatal(err)
	}
	listed := first.(*mcp.ListToolsResult)
	meta := listed.Meta["re8ch.com/catalog"].(map[string]any)
	if meta["consumerAcknowledged"] != false || meta["complete"] != true || listed.Meta["existing"] != "preserved" {
		t.Fatalf("metadata: %#v", listed.Meta)
	}
	if listed.Tools[0].Meta["re8ch.com/input-schema-sha256"] == "" || tool.Meta != nil || len(result.Meta) != 1 {
		t.Fatal("missing schema hash or shared result mutated")
	}
	second, _ := invoke(context.Background(), "tools/list", nil)
	if meta["descriptorEpoch"] != second.(*mcp.ListToolsResult).Meta["re8ch.com/catalog"].(map[string]any)["descriptorEpoch"] {
		t.Fatal("unchanged list changed epoch")
	}
	tool.InputSchema = map[string]any{"type": "object", "required": []string{"redirectUri"}}
	third, _ := invoke(context.Background(), "tools/list", nil)
	if meta["descriptorEpoch"] == third.(*mcp.ListToolsResult).Meta["re8ch.com/catalog"].(map[string]any)["descriptorEpoch"] {
		t.Fatal("changed static schema retained epoch")
	}
}

func TestCatalogEpochHidesPreviousOrganizationDynamicTools(t *testing.T) {
	result := &mcp.ListToolsResult{Tools: []*mcp.Tool{
		{Name: "static", InputSchema: map[string]any{"type": "object"}},
		{Name: "private", InputSchema: map[string]any{"type": "object"}, Meta: mcp.Meta{"re8ch.com/catalog": map[string]any{"tenantRef": "acme"}}},
	}}
	invoke := catalogEpochMiddleware(func(context.Context, string, mcp.Request) (mcp.Result, error) { return result, nil })
	for _, tenant := range []string{"acme", "other", ""} {
		ctx := context.WithValue(context.Background(), identityKey{}, identity{Tenant: tenant, Subject: "user"})
		value, err := invoke(ctx, "tools/list", nil)
		if err != nil {
			t.Fatal(err)
		}
		wanted := 1
		if tenant == "acme" {
			wanted = 2
		}
		if len(value.(*mcp.ListToolsResult).Tools) != wanted {
			t.Fatalf("tenant %q received previous organization descriptors", tenant)
		}
	}
	if len(result.Tools) != 2 {
		t.Fatal("shared SDK result mutated")
	}
}
