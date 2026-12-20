package main

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"regexp"
	"time"
)

var eightiOperationID = regexp.MustCompile("^op_[a-f0-9]{32}$")

// Count accepted provider operations, never attempts or client-supplied amounts.
// Billing owns price selection and settlement. The outbox contains no directory data.
func (s *server) recordEightiRead(tenant string, entry mcpCatalogEntry, raw []byte) error {
	op := entry.operation
	if op == nil || op.Owner != "8iops" || op.Method != "get" || op.Audience != "https://eighti.service.re8ch.com" {
		return nil
	}
	var service, path, scope, field string
	switch op.ToolRef {
	case "tool://8iops/agent-directory":
		service, path, scope, field = "8iops/agent-runtime.v1", "/v1/agents", "agents.read", "agents"
	case "tool://8iops/tool-catalog":
		service, path, scope, field = "8iops/tool-catalog.v1", "/v1/catalog", "catalog.read", "items"
	default:
		return nil
	}
	invalid := errors.New("invalid 8i read receipt")
	if len(op.Scopes) != 1 || op.Scopes[0] != scope || entry.Definition.Endpoint != op.Audience+path || entry.Definition.BindingRef == "" || tenant == "" {
		return invalid
	}
	var response struct {
		Operation string                     `json:"operationId"`
		Result    map[string]json.RawMessage `json:"result"`
		Error     json.RawMessage            `json:"error"`
	}
	var org string
	var items []map[string]json.RawMessage
	if json.Unmarshal(raw, &response) != nil || !eightiOperationID.MatchString(response.Operation) || response.Error != nil || json.Unmarshal(response.Result["organizationRef"], &org) != nil || org != tenant || json.Unmarshal(response.Result[field], &items) != nil || items == nil {
		return invalid
	}
	for _, item := range items {
		key := "agentRef"
		if field == "items" {
			key = "toolName"
		}
		var name string
		if json.Unmarshal(item[key], &name) != nil || name == "" {
			return invalid
		}
	}
	if s.ledger == nil {
		return errors.New("8i usage ledger unavailable")
	}
	hash := sha256.Sum256([]byte(tenant + "\x00" + service + "\x00" + response.Operation))
	id := "ue_" + hex.EncodeToString(hash[:16])
	now := time.Now().UTC()
	stamp := now.Format(time.RFC3339Nano)
	event, err := eventJSON(map[string]any{
		"eventId": id, "tenantRef": tenant, "resourceRef": entry.Definition.BindingRef, "serviceClass": service,
		"meter": "successful_calls", "quantity": float64(1), "unit": "call", "regionRef": "managed",
		"periodStart": now.Add(-time.Microsecond).Format(time.RFC3339Nano), "periodEnd": stamp, "observedAt": stamp,
		"sourceOperationId": response.Operation, "schemaVersion": "usage.re8ch.com/v1",
		"dimensions":     map[string]any{"toolRef": op.ToolRef, "revision": entry.Revision},
		"pricingApplied": false, "accountingPosted": false,
	})
	if err != nil {
		return err
	}
	_, err = s.ledger.Exec("INSERT INTO usage_outbox(event_id,tenant_ref,resource_ref,event_json,created_at) VALUES(?,?,?,?,?) ON CONFLICT(event_id) DO NOTHING", id, tenant, entry.Definition.BindingRef, string(event), stamp)
	if err != nil {
		return errors.New("8i usage outbox unavailable")
	}
	return nil
}
