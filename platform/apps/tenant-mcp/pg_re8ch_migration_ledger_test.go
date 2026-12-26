package main

import (
	"context"
	"database/sql"
	"encoding/hex"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"testing"

	"github.com/modelcontextprotocol/go-sdk/mcp"
)

func migrationFixtureResult(value map[string]any) *mcp.CallToolResult {
	encoded, _ := json.Marshal(value)
	return &mcp.CallToolResult{Content: []mcp.Content{&mcp.TextContent{Text: string(encoded)}}}
}

func migrationFixtureDB(t *testing.T) *sql.DB {
	t.Helper()
	db, err := sql.Open("sqlite", ":memory:")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { db.Close() })
	db.SetMaxOpenConns(1)
	_, err = db.Exec("ATTACH DATABASE ':memory:' AS tenant_runtime; CREATE TABLE tenant_runtime.admin_database_operations(organization_ref TEXT,idempotency_key TEXT,request_hash TEXT,state TEXT,result_json TEXT,created_at TEXT,updated_at TEXT,PRIMARY KEY(organization_ref,idempotency_key));")
	if err != nil {
		t.Fatal(err)
	}
	return db
}

func migrationAuditFixture(t *testing.T, db *sql.DB, input map[string]any, proof string) (*mcp.CallToolResult, bool) {
	t.Helper()
	if input["database"] != pgRe8chRuntimeDatabase {
		t.Fatal("audit used catalog or another database")
	}
	query, _ := input["sql"].(string)
	sqliteQuery := regexp.MustCompile(`convert_from\(decode\('([a-f0-9]*)','hex'\),'UTF8'\)`).ReplaceAllStringFunc(query, func(v string) string {
		decoded, err := hex.DecodeString(strings.Split(v, "'")[1])
		if err != nil {
			t.Fatal(err)
		}
		return "'" + strings.ReplaceAll(string(decoded), "'", "''") + "'"
	})
	if input["readOnly"] == true {
		rows := [][]any{}
		switch {
		case strings.Contains(query, "to_regclass"):
			if proof == "absent" {
				rows = [][]any{{"absent"}}
			} else {
				rows = [][]any{{"present"}}
			}
		case query == tenantRuntimeBootstrapVerificationSQL:
			rows = [][]any{{proof}}
		default:
			result, err := db.Query(sqliteQuery)
			if err != nil {
				t.Fatal(err)
			}
			defer result.Close()
			for result.Next() {
				var hash, state string
				var value sql.NullString
				if err = result.Scan(&hash, &state, &value); err != nil {
					t.Fatal(err)
				}
				var text any
				if value.Valid {
					text = value.String
				}
				rows = append(rows, []any{hash, state, text})
			}
		}
		return migrationFixtureResult(map[string]any{"status": "executed", "database": pgRe8chRuntimeDatabase, "rows": rows}), true
	}
	if strings.HasPrefix(query, "INSERT INTO tenant_runtime.admin_database_operations") || strings.HasPrefix(query, "UPDATE tenant_runtime.admin_database_operations") {
		if input["apply"] == true {
			if _, err := db.Exec(sqliteQuery); err != nil {
				t.Fatal(err)
			}
			return migrationFixtureResult(map[string]any{"status": "executed", "database": pgRe8chRuntimeDatabase}), true
		}
		return migrationFixtureResult(map[string]any{"status": "planned", "database": pgRe8chRuntimeDatabase, "planHash": "backend-plan"}), true
	}
	return nil, false
}

func TestBootstrapRecoveryUsesVerifiedTargetLedgerWithoutReapplyingSQL(t *testing.T) {
	for _, proof := range []string{"verified", "mismatch", "absent"} {
		t.Run(proof, func(t *testing.T) {
			target := migrationFixtureDB(t)
			upstreamServer := mcp.NewServer(&mcp.Implementation{Name: "target", Version: "1"}, nil)
			mcp.AddTool(upstreamServer, &mcp.Tool{Name: "postgres_admin_sql"}, func(_ context.Context, _ *mcp.CallToolRequest, input map[string]any) (*mcp.CallToolResult, any, error) {
				if result, handled := migrationAuditFixture(t, target, input, proof); handled {
					return result, nil, nil
				}
				t.Fatal("recovery attempted to execute original bootstrap SQL")
				return nil, nil, nil
			})
			upstream := httptest.NewServer(mcp.NewStreamableHTTPHandler(func(*http.Request) *mcp.Server { return upstreamServer }, &mcp.StreamableHTTPOptions{Stateless: true, JSONResponse: true}))
			defer upstream.Close()
			registry := filepath.Join(t.TempDir(), "modules.json")
			writeRegistry(t, registry, map[string]platformBackend{"ops_admin": {URL: upstream.URL, AuthMode: "none"}})
			t.Setenv("PLATFORM_MODULE_REGISTRY", registry)
			s := &server{}
			defer func() {
				if s.modules != nil {
					s.modules.close()
				}
			}()
			query, err := os.ReadFile("../../../operations/supabase-billing/tenant-runtime-state.sql")
			if err != nil {
				t.Fatal(err)
			}
			plan, hash, err := pgRe8chMigrationPlan(tenantRuntimeBootstrapName, string(query))
			if err != nil {
				t.Fatal(err)
			}
			input := pgRe8chMigrationApplyInput{Name: tenantRuntimeBootstrapName, Query: string(query), PlanHash: hash, ApprovalID: "re8ch/service-backend#3749", IdempotencyKey: "recover-3749-native-target"}
			result, _, err := s.applyGovernedPgRe8chMigration(context.Background(), input, plan, hash)
			var count int
			if scanErr := target.QueryRow("SELECT count(*) FROM tenant_runtime.admin_database_operations").Scan(&count); scanErr != nil {
				t.Fatal(scanErr)
			}
			if proof != "verified" {
				if err == nil || count != 0 {
					t.Fatalf("unverified recovery accepted: rows=%d err=%v", count, err)
				}
				return
			}
			if err != nil || result.IsError || count != 1 {
				t.Fatalf("verified recovery failed: rows=%d err=%v", count, err)
			}
			replay, _, err := s.applyGovernedPgRe8chMigration(context.Background(), input, plan, hash)
			if err != nil || replay.Meta["re8ch.com/idempotent-replay"] != true {
				t.Fatalf("target audit replay failed: %v", err)
			}
			changed := input
			changed.ApprovalID = "another-approval"
			if _, _, err = s.applyGovernedPgRe8chMigration(context.Background(), changed, plan, hash); err == nil {
				t.Fatal("recovery accepted changed approval for existing key")
			}

		})
	}
}
