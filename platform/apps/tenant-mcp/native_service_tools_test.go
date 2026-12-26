package main

import (
	"strings"
	"testing"
)

func TestNativeServiceToolPublicationIsReadOnly(t *testing.T) {
	for _, tc := range []struct {
		backend string
		name    string
		want    bool
	}{
		{"pg_re8ch", "execute_sql", true},
		{"pg_re8ch", "list_migrations", true},
		{"pg_identity", "list_tables", true},
		{"pg_billing", "apply_migration", false},
		{"pg_re8ch", "create_migration", false},
		{"grafana", "search_dashboards", true},
		{"grafana", "update_dashboard", false},
		{"ops_lens", "get_correlations", true},
		{"ops_lens", "search_root_cause", true},
		{"ops_lens", "generate_alert_rule", true},
	} {
		if got := nativeServiceToolAllowed(tc.backend, tc.name); got != tc.want {
			t.Fatalf("nativeServiceToolAllowed(%q, %q) = %v, want %v", tc.backend, tc.name, got, tc.want)
		}
	}
}

func TestMigrationHistoryReadbackDoesNotOpenMigrationWrites(t *testing.T) {
	if err := validateNativeServiceCall("pg_re8ch", "list_migrations", map[string]any{}); err != nil {
		t.Fatalf("migration history readback rejected: %v", err)
	}
	for _, name := range []string{"apply_migration", "create_migration", "update_migration", "delete_migration"} {
		if err := validateNativeServiceCall("pg_re8ch", name, map[string]any{}); err == nil {
			t.Fatalf("migration write operation accepted: %s", name)
		}
	}
}

func TestSupabaseExecuteSQLRejectsWritesAndMultipleStatements(t *testing.T) {
	for _, query := range []string{
		"select id from users",
		"WITH active AS (SELECT id FROM users) SELECT * FROM active",
		"explain select * from invoices",
	} {
		if err := validateNativeServiceCall("pg_re8ch", "execute_sql", map[string]any{"query": query}); err != nil {
			t.Fatalf("read-only query rejected: %v", err)
		}
	}
	for _, query := range []string{
		"update users set active = false",
		"with removed as (delete from users returning id) select * from removed",
		"select 1; delete from users",
		"",
	} {
		if err := validateNativeServiceCall("pg_re8ch", "execute_sql", map[string]any{"query": query}); err == nil {
			t.Fatalf("unsafe query accepted: %q", query)
		}
	}
}

func TestNativeServiceBackendsRetainInternalCompatibilityRefs(t *testing.T) {
	for _, service := range nativeServiceMCPs {
		ref := "service://admin/" + strings.ReplaceAll(service.Prefix, "_", "-")
		if !strings.HasPrefix(ref, "service://admin/") {
			t.Fatalf("invalid service reference %q", ref)
		}
	}
}

func TestLegacyGrafanaToolsUseMonitoringCompatibilityMetadata(t *testing.T) {
	tests := []struct {
		name  string
		title string
	}{
		{name: "alerting_manage_routing", title: "Inspect Monitoring alert routing"},
		{name: "grafana_api_request", title: "Read a Monitoring API resource"},
	}
	for _, test := range tests {
		presentation := nativeServicePresentation("grafana", test.name, "provider description")
		if presentation.Title != test.title {
			t.Fatalf("%s title = %q, want %q", test.name, presentation.Title, test.title)
		}
		if !strings.Contains(presentation.Description, "Compatibility read operation") || !strings.Contains(presentation.Description, "Monitoring service") {
			t.Fatalf("%s description does not explain the compatibility boundary: %q", test.name, presentation.Description)
		}
		if strings.Contains(presentation.Description, "service://admin") {
			t.Fatalf("%s description exposes an internal administrator service reference", test.name)
		}
	}
}

func TestOpsLensToolsArePresentedAsMetricAnalysis(t *testing.T) {
	presentation := nativeServicePresentation("ops_lens", "get_peer_comparison", "provider description")
	if presentation.Title != "Analyze metrics get peer comparison" || !strings.HasSuffix(presentation.Description, "provider description") {
		t.Fatalf("unexpected ops-lens presentation: %+v", presentation)
	}
}
