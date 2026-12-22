package main

import (
	"encoding/json"
	"path/filepath"
	"strings"
	"testing"
)

func TestEightiReadMeter(t *testing.T) {
	s := testServer(t)
	var err error
	s.ledger, err = openLedger(filepath.Join(t.TempDir(), "usage.db"))
	if err != nil {
		t.Fatal(err)
	}
	defer s.ledger.Close()
	for _, tc := range []struct{ tool, scope, path, field, service string }{
		{"agent-directory", "agents.read", "/v1/agents", "agents", "agent-runtime"},
		{"tool-catalog", "catalog.read", "/v1/catalog", "items", "tool-catalog"},
	} {
		op := &catalogOperation{Method: "get", Owner: "8iops", ToolRef: "tool://8iops/" + tc.tool, Audience: "https://eighti.service.re8ch.com", Scopes: []string{tc.scope}}
		entry := mcpCatalogEntry{operation: op, Definition: mcpCatalogDefinition{Endpoint: op.Audience + tc.path, BindingRef: "toolbind_" + tc.tool}}
		ok := `{"operationId":"op_0123456789abcdef0123456789abcdef","result":{"organizationRef":"8iops","` + tc.field + `":[]}}`
		for _, bad := range []string{`{}`, strings.Replace(ok, "8iops", "other", 1), strings.Replace(ok, "[]", "null", 1), strings.Replace(ok, "[]", "[{}]", 1), strings.Replace(ok, "op_", "invalid", 1), strings.Replace(ok, `"result"`, `"error":{},"result"`, 1)} {
			if s.recordEightiRead("8iops", entry, []byte(bad)) == nil {
				t.Fatal("invalid receipt accepted")
			}
		}
		var n int
		count := func(want int) {
			if err := s.ledger.QueryRow("SELECT count(*) FROM usage_outbox WHERE resource_ref=?", entry.Definition.BindingRef).Scan(&n); err != nil || n != want {
				t.Fatal(n, err)
			}
		}
		op.Owner = "re8ch"
		if err := s.recordEightiRead("8iops", entry, []byte(ok)); err != nil {
			t.Fatal(err)
		}
		op.Owner = "8iops"
		count(0)
		for i := 0; i < 2; i++ {
			if err := s.recordEightiRead("8iops", entry, []byte(ok)); err != nil {
				t.Fatal(err)
			}
		}
		count(1)
		var raw string
		var event map[string]any
		if s.ledger.QueryRow("SELECT event_json FROM usage_outbox WHERE resource_ref=?", entry.Definition.BindingRef).Scan(&raw) != nil || json.Unmarshal([]byte(raw), &event) != nil || event["quantity"] != float64(1) || event["serviceClass"] != "8iops/"+tc.service+".v1" || event["accountingPosted"] != false || event["pricingApplied"] != false {
			t.Fatal("invalid event")
		}
		// A new provider operation counts once even if its nonempty result is delivered twice.
		row := `[{"agentRef":"agent-sample"}]`
		if tc.field == "items" {
			row = `[{"toolName":"sample.read"}]`
		}
		second := strings.Replace(strings.Replace(ok, "op_0", "op_1", 1), "[]", row, 1)
		for i := 0; i < 2; i++ {
			if err := s.recordEightiRead("8iops", entry, []byte(second)); err != nil {
				t.Fatal(err)
			}
		}
		count(2)
		var retained int
		if err := s.ledger.QueryRow("SELECT count(*) FROM usage_outbox WHERE event_json LIKE '%agent-sample%' OR event_json LIKE '%sample.read%'").Scan(&retained); err != nil || retained != 0 {
			t.Fatal("provider records retained", err)
		}

	}
}
