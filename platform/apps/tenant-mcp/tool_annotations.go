package main

import "github.com/modelcontextprotocol/go-sdk/mcp"

// Classify the entire supported behavior, including apply=true and all actions
// of multiplexed tools. These are client hints, never authorization controls.
// Keep names explicit so a newly published tool requires a metadata review.
func toolAnnotations(name string) *mcp.ToolAnnotations {
	readOnly, destructive, openWorld := false, false, false
	switch name {
	case "mail_query", "mail_read", "calendar_query", "contacts_query", "files_list", "files_read", "stalwart_capabilities", "stalwart_mail_query", "stalwart_mail_read", "stalwart_calendar_query", "stalwart_contacts_query", "stalwart_files_list", "stalwart_files_read", "tenant_access_status", "tenant_credits_wallets_list", "tenant_organization_context_list", "tenant_self_service_capabilities", "agent_directory_list", "tenant_capabilities_list", "tenant_claim_plan", "tenant_claim_get", "tenant_claim_list", "tenant_usage_summary_get",
		"tenant_namespace_list", "byoc_registration_list", "byoc_connection_list",
		"service_catalog_list", "service_instance_plan", "service_instance_get", "service_instance_list", "service_binding_list",
		"service_instance_capabilities",
		"usage_summary_get", "usage_events_list", "operation_get", "dynamic_skill_search", "dynamic_skill_load",
		"harbor_project_get", "harbor_repository_list", "harbor_artifact_list", "harbor_artifact_get", "harbor_vulnerability_report_get",
		"harbor_sbom_get", "harbor_accessory_list", "harbor_audit_log_list", "harbor_build_get", "harbor_build_list",
		"runtime_image_catalog", "model_gateway_catalog",
		"grafana_capability_list", "grafana_capability_get", "grafana_datasource_list", "grafana_datasource_get",
		"grafana_query", "grafana_analyze", "grafana_indicators", "grafana_correlate",
		"monitoring_catalog", "monitoring_query", "monitoring_analyze", "tenant_kubernetes_get", "artc_kubernetes_read",
		"platform_cluster_bindings_list", "platform_kubernetes_resource_read", "platform_nodes_list", "platform_nodes_get", "platform_nodes_reachability", "ssh_broker_targets_list",
		"tenant_catalog_session_probe", "platform_database_governance_inventory", "platform_observability_status", "platform_stalwart_status", "pg_re8ch_migration_preview":
		readOnly = true
	case "platform_network_product_capabilities":
		readOnly = true
	case "platform_network_product_delivery":
		destructive = true
	case "tenant_secret_metadata_list", "tenant_exposure_list", "tenant_exposure_get":
		readOnly = true
	case "byoc_cluster_register", "tenant_namespace_create", "service_binding_create", "tenant_human_access_issue", "harbor_artifact_scan_start", "harbor_tag_create", "oauth_application_register", "oauth_application_register_litellm", "oauth_application_register_platform_service":
		// Additive operations against the configured tenant platform.
	case "agent_session_describe":
		// Updates only this caller-owned temporary Agent's public coarse status.
	case "collaboration_connection", "calendar_respond", "stalwart_mail_send", "stalwart_calendar_respond", "stalwart_contacts_write", "stalwart_calendar_subscribe", "service_instance_invoke":
		destructive, openWorld = true, true
	case "oauth_application_lifecycle_set":
		destructive = true
	case "tenant_secret_upsert":
		// Replaces existing write-only Secret data and cannot restore prior values.
		destructive = true
	case "tenant_exposure_create":
		// Reconciles an externally reachable endpoint through the platform PublicEdge.
		openWorld = true
	case "model_gateway_chat":
		// Sends content to a configured provider and consumes native gateway quota.
		openWorld = true
	case "dynamic_skill_submit":
		// Stores caller-supplied workflow text for an independently reviewed platform process.
		openWorld = true
	case "tenant_claim_create", "service_instance_create":
		// Workloads/builds may fetch tenant-selected images or source repositories.
		openWorld = true
	case "platform_stalwart_admin", "platform_collaboration_adopt", "platform_agent_session_bootstrap":
		// The tool includes an apply action, but the provider target and patch surface are closed.
		destructive = true
	case "tenant_claim_update", "service_instance_update", "tenant_kubernetes_apply", "artc_kubernetes_apply", "artc_kubernetes_admin", "platform_kubernetes_resource_apply", "platform_postgres_admin_sql", "platform_kubectl_exec", "platform_node_ssh_exec", "harbor_build_start", "runtime_image_build", "github_governance":
		// Can replace existing state and execute tenant-selected workloads/commands.
		destructive, openWorld = true, true
	case "runtime_source_credential":
		// Mints or revokes a purpose-bound external authorization and its broker projection.
		destructive, openWorld = true, true
	case "reconcile_control_plane_authentication_config":
		// Replaces two fixed control-plane resources from a verified Git revision.
		destructive = true
	case "platform_litellm_openoauth_credential_project", "platform_service_openoauth_credential_project", "platform_agent_federation_webhook_credential_project", "platform_agent_federation_collaboration_webhook_credential_project", "platform_harbor_openoauth_reconcile", "platform_harbor_openoauth_identity_migrate", "platform_ledger_postgrest_credential_rotate":
		// Replaces only fixed platform credentials or authentication state from reviewed inputs.
		destructive = true
	case "pg_re8ch_migration_apply":
		// Applies reviewed SQL to one fixed Supabase project through an exact preview.
		destructive = true
	case "tenant_claim_renew", "tenant_claim_cancel", "tenant_namespace_delete", "byoc_connection_revoke",
		"service_instance_suspend", "service_instance_resume", "service_instance_delete", "service_binding_revoke",
		"harbor_tag_delete", "harbor_build_cancel", "runtime_image_manage", "grafana_exploration_save", "grafana_exploration_delete",
		"grafana_render", "monitoring_dashboard", "tenant_kubernetes_delete", "tenant_secret_delete", "tenant_exposure_delete", "tenant_organization_context_select", "platform_kubernetes_resource_delete", "platform_organization", "platform_user":
		// Includes updates/revocations and render's temporary dashboard cleanup.
		destructive = true
	default:
		panic("missing reviewed MCP tool annotations: " + name)
	}
	return &mcp.ToolAnnotations{ReadOnlyHint: readOnly, DestructiveHint: &destructive, OpenWorldHint: &openWorld}
}
