package main

import (
	"context"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

// The backend accepts SQL rather than bound parameters; hex encoding keeps audit
// values independent of PostgreSQL string-literal settings.
func migrationSQLLiteral(value string) string {
	return "convert_from(decode('" + hex.EncodeToString([]byte(value)) + "','hex'),'UTF8')"
}

func (s *server) migrationTargetRows(ctx context.Context, query string) ([][]any, error) {
	result, err := s.callAdminDatabaseBackend(ctx, map[string]any{"database": pgRe8chRuntimeDatabase, "sql": query, "readOnly": true, "transactional": true, "maxRows": 100, "timeoutSeconds": 30})
	if err != nil {
		return nil, err
	}
	value, err := migrationBackendResult(result)
	if err != nil || value["status"] != "executed" || value["database"] != pgRe8chRuntimeDatabase || value["truncated"] == true {
		return nil, errors.New("migration target audit read failed")
	}
	raw, ok := value["rows"].([]any)
	if !ok {
		return nil, errors.New("migration target audit rows unavailable")
	}
	rows := make([][]any, 0, len(raw))
	for _, row := range raw {
		fields, ok := row.([]any)
		if !ok {
			return nil, errors.New("invalid migration target audit row")
		}
		rows = append(rows, fields)
	}
	return rows, nil
}

func (s *server) migrationTargetWrite(ctx context.Context, input pgRe8chMigrationApplyInput, query string) error {
	audit := input
	audit.Query = query
	hash, _ := canonicalHash(map[string]any{"parent": input.IdempotencyKey, "query": query})
	audit.IdempotencyKey = "migration-audit:" + strings.TrimPrefix(hash, "sha256:")
	_, err := s.applyPgRe8chMigration(ctx, audit)
	return err
}

func (s *server) completeTargetMigration(ctx context.Context, input pgRe8chMigrationApplyInput, key, requestHash string, result *mcp.CallToolResult, insert bool) error {
	encoded, err := json.Marshal(result)
	if err != nil {
		return err
	}
	now := stamp()
	query := "UPDATE tenant_runtime.admin_database_operations SET state='completed',result_json=" + migrationSQLLiteral(string(encoded)) + ",updated_at=" + migrationSQLLiteral(now) + " WHERE organization_ref='admin' AND idempotency_key=" + migrationSQLLiteral(key) + " AND request_hash=" + migrationSQLLiteral(requestHash) + " AND state='pending'"
	if insert {
		query = "INSERT INTO tenant_runtime.admin_database_operations(organization_ref,idempotency_key,request_hash,state,result_json,created_at,updated_at) VALUES('admin'," + migrationSQLLiteral(key) + "," + migrationSQLLiteral(requestHash) + ",'completed'," + migrationSQLLiteral(string(encoded)) + "," + migrationSQLLiteral(now) + "," + migrationSQLLiteral(now) + ")"
	}
	if err = s.migrationTargetWrite(ctx, input, query); err != nil {
		return err
	}
	rows, err := s.migrationTargetRows(ctx, "SELECT request_hash,state,result_json FROM tenant_runtime.admin_database_operations WHERE organization_ref='admin' AND idempotency_key="+migrationSQLLiteral(key))
	if err != nil {
		return err
	}
	if len(rows) != 1 || len(rows[0]) != 3 || rows[0][0] != requestHash || rows[0][1] != "completed" || rows[0][2] != string(encoded) {
		return errors.New("migration target completion readback mismatch")
	}
	return nil
}

func (s *server) applyGovernedPgRe8chMigration(ctx context.Context, input pgRe8chMigrationApplyInput, plan map[string]any, expected string) (*mcp.CallToolResult, any, error) {
	requestHash, err := canonicalHash(map[string]any{"plan": plan, "planHash": input.PlanHash, "approvalId": input.ApprovalID, "idempotencyKey": input.IdempotencyKey})
	if err != nil {
		return nil, nil, err
	}
	key := "pg-re8ch-migration:" + input.IdempotencyKey
	rows, err := s.migrationTargetRows(ctx, "SELECT CASE WHEN to_regclass('tenant_runtime.admin_database_operations') IS NULL THEN 'absent' ELSE 'present' END AS ledger_state")
	if err != nil {
		return nil, nil, err
	}
	if len(rows) != 1 || len(rows[0]) != 1 {
		return nil, nil, errors.New("migration target ledger state unavailable")
	}
	if rows[0][0] != "present" && rows[0][0] != "absent" {
		return nil, nil, errors.New("invalid migration target ledger state")
	}
	present := rows[0][0] == "present"
	bootstrap := isTenantRuntimeBootstrap(input.Name, plan["sqlSha256"])
	if (input.Name == tenantRuntimeBootstrapName || plan["sqlSha256"] == tenantRuntimeBootstrapSHA256) && !bootstrap {
		return nil, nil, errors.New("bootstrap recovery requires the exact reviewed name and SQL digest")
	}
	if !present && !bootstrap {
		return nil, nil, errors.New("migration target ledger requires the reviewed bootstrap")
	}
	if present {
		rows, err = s.migrationTargetRows(ctx, "SELECT request_hash,state,result_json FROM tenant_runtime.admin_database_operations WHERE organization_ref='admin' AND idempotency_key="+migrationSQLLiteral(key))
		if err != nil {
			return nil, nil, err
		}
		if len(rows) > 1 {
			return nil, nil, errors.New("migration target ledger returned duplicate operations")
		}
		if len(rows) == 1 {
			row := rows[0]
			if len(row) != 3 || row[0] != requestHash {
				return nil, nil, errors.New("idempotencyKey was already used for a different migration")
			}
			encoded, ok := row[2].(string)
			if row[1] != "completed" || !ok || encoded == "" {
				return nil, nil, errors.New("migration outcome is pending; inspect audit evidence before retrying")
			}
			var result mcp.CallToolResult
			if json.Unmarshal([]byte(encoded), &result) != nil {
				return nil, nil, errors.New("stored migration result is invalid")
			}
			if result.Meta == nil {
				result.Meta = mcp.Meta{}
			}
			result.Meta["re8ch.com/idempotent-replay"] = true
			return &result, nil, nil
		}
	}
	if bootstrap && present {
		rows, err = s.migrationTargetRows(ctx, tenantRuntimeBootstrapVerificationSQL)
		if err != nil {
			return nil, nil, err
		}
		if len(rows) != 1 || len(rows[0]) != 1 || rows[0][0] != "verified" {
			return nil, nil, errors.New("existing bootstrap does not match the reviewed schema; recovery refused")
		}
		value := map[string]any{"status": "verified-existing", "database": pgRe8chRuntimeDatabase, "name": input.Name, "sqlSha256": tenantRuntimeBootstrapSHA256, "planHash": expected, "credentialMaterialReturned": false}
		data, _ := json.Marshal(value)
		result := &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: string(data)}}, StructuredContent: value, Meta: mcp.Meta{"re8ch.com/bootstrap-ledger": "recovered-verified-target"}}
		if err = s.completeTargetMigration(ctx, input, key, requestHash, result, true); err != nil {
			return nil, nil, err
		}
		return result, nil, nil
	}
	if !present {
		rows, err = s.migrationTargetRows(ctx, "SELECT count(*)::text FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='tenant_runtime' AND c.relkind IN ('r','p')")
		if err != nil {
			return nil, nil, err
		}
		if len(rows) != 1 || len(rows[0]) != 1 || rows[0][0] != "0" {
			return nil, nil, errors.New("partial bootstrap state requires investigation")
		}
	} else {
		now := stamp()
		query := fmt.Sprintf("INSERT INTO tenant_runtime.admin_database_operations(organization_ref,idempotency_key,request_hash,state,result_json,created_at,updated_at) VALUES('admin',%s,%s,'pending',NULL,%s,%s)", migrationSQLLiteral(key), migrationSQLLiteral(requestHash), migrationSQLLiteral(now), migrationSQLLiteral(now))
		if err = s.migrationTargetWrite(ctx, input, query); err != nil {
			return nil, nil, err
		}
	}
	result, err := s.applyPgRe8chMigration(ctx, input)
	if err != nil {
		return nil, nil, err
	}
	if bootstrap {
		rows, err = s.migrationTargetRows(ctx, tenantRuntimeBootstrapVerificationSQL)
		if err != nil {
			return nil, nil, err
		}
		if len(rows) != 1 || len(rows[0]) != 1 || rows[0][0] != "verified" {
			return nil, nil, errors.New("bootstrap apply did not produce the reviewed schema")
		}
	}
	if result.Meta == nil {
		result.Meta = mcp.Meta{}
	}
	result.Meta["re8ch.com/plan-hash"] = expected
	result.Meta["re8ch.com/sql-sha256"] = plan["sqlSha256"]
	if err = s.completeTargetMigration(ctx, input, key, requestHash, result, !present); err != nil {
		return nil, nil, err
	}
	return result, nil, nil
}
