package main

import (
	"crypto/sha256"
	_ "embed"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"regexp"
	"strconv"
	"strings"
	"unicode/utf16"
)

//go:embed service_catalog.json
var serviceCatalogJSON []byte

func serviceCatalog() ([]map[string]any, error) {
	var result []map[string]any
	err := json.Unmarshal(serviceCatalogJSON, &result)
	return result, err
}

func canonicalJSON(value any) ([]byte, error) {
	var buffer strings.Builder
	encoder := json.NewEncoder(&buffer)
	encoder.SetEscapeHTML(false)
	if err := encoder.Encode(value); err != nil {
		return nil, err
	}
	var escaped strings.Builder
	for _, character := range strings.TrimSuffix(buffer.String(), "\n") {
		if character <= 127 {
			escaped.WriteRune(character)
			continue
		}
		if character <= 0xffff {
			fmt.Fprintf(&escaped, "\\u%04x", character)
			continue
		}
		first, second := utf16.EncodeRune(character)
		fmt.Fprintf(&escaped, "\\u%04x\\u%04x", first, second)
	}
	return []byte(escaped.String()), nil
}

func canonicalHash(value any) (string, error) {
	raw, err := canonicalJSON(value)
	if err != nil {
		return "", err
	}
	digest := sha256.Sum256(raw)
	return "sha256:" + hex.EncodeToString(digest[:]), nil
}

func catalogEntry(serviceClass string) (map[string]any, error) {
	items, err := serviceCatalog()
	if err != nil {
		return nil, err
	}
	for _, item := range items {
		if item["serviceClass"] == serviceClass {
			return item, nil
		}
	}
	return nil, errors.New("serviceClass is not published")
}

func stringMember(values any, item string) bool {
	array, _ := values.([]any)
	for _, raw := range array {
		if raw == item {
			return true
		}
	}
	return false
}

func intValue(value any) int {
	switch typed := value.(type) {
	case float64:
		return int(typed)
	case int:
		return typed
	case json.Number:
		n, _ := typed.Int64()
		return int(n)
	case string:
		n, _ := strconv.Atoi(typed)
		return n
	}
	return 0
}

func forbiddenCredentialField(key string) bool {
	var builder strings.Builder
	for _, character := range strings.ToLower(key) {
		if character >= 'a' && character <= 'z' || character >= '0' && character <= '9' {
			builder.WriteRune(character)
		}
	}
	normalized := builder.String()
	if normalized == "tokenbudget" {
		return false
	}
	for _, marker := range []string{"password", "token", "secret", "kubeconfig", "privatekey", "credential"} {
		if strings.Contains(normalized, marker) {
			return true
		}
	}
	return false
}

func checkedSpec(spec, previous map[string]any) (map[string]any, error) {
	allowed := map[string]bool{"serviceClass": true, "planRef": true, "regionRef": true, "desiredState": true, "parameters": true, "labels": true}
	for key := range spec {
		if !allowed[key] {
			return nil, errors.New("unknown service fields: " + key)
		}
	}
	serviceClass := asString(spec, "serviceClass")
	product, err := catalogEntry(serviceClass)
	if err != nil {
		return nil, err
	}
	if !stringMember(product["plans"], asString(spec, "planRef")) {
		return nil, errors.New("planRef is not published for serviceClass")
	}
	if !stringMember(product["regions"], asString(spec, "regionRef")) {
		return nil, errors.New("regionRef is not published for serviceClass")
	}
	desired := asString(spec, "desiredState")
	if desired == "" {
		desired = "Ready"
	}
	if desired != "Ready" && desired != "Suspended" && desired != "Deleted" {
		return nil, errors.New("invalid desiredState")
	}
	parameters := map[string]any{}
	if value, ok := spec["parameters"]; ok && value != nil {
		parsed, ok := value.(map[string]any)
		if !ok {
			return nil, errors.New("parameters must be an object")
		}
		parameters = parsed
	}
	for key := range parameters {
		if forbiddenCredentialField(key) {
			return nil, errors.New("credential material is forbidden")
		}
		if !stringMember(product["parameters"], key) {
			return nil, errors.New("unknown parameters: " + key)
		}
	}
	switch serviceClass {
	case "compute.cloud-functions.v1":
		for key, pattern := range map[string]string{
			"databaseInstance": "^[a-z][a-z0-9-]{0,61}[a-z0-9]$",
			"runtimeBindingID": "^[a-f0-9]{32}$",
		} {
			if _, present := parameters[key]; present && !regexp.MustCompile(pattern).MatchString(asString(parameters, key)) {
				return nil, errors.New("invalid function revision field: " + key)
			}
		}
		for key, pattern := range map[string]string{
			"registryInstance": "^[a-z][a-z0-9-]{0,61}[a-z0-9]$",
			"imageRepository":  "^[a-z0-9]+([._-][a-z0-9]+)*$",
			"imageDigest":      "^sha256:[0-9a-f]{64}$",
			"sourceRevision":   "^[0-9a-f]{40}$",
		} {
			value := asString(parameters, key)
			if len(value) > 128 || !regexp.MustCompile(pattern).MatchString(value) {
				return nil, errors.New("invalid function revision field: " + key)
			}
		}
	case "database.postgresql.shared.v1":
		if asString(spec, "planRef") != "standard" {
			return nil, errors.New("PostgreSQL publishes only the standard plan")
		}
		if len(parameters) > 0 && (intValue(parameters["storageGiB"]) < 1 || intValue(parameters["storageGiB"]) > 1024) {
			return nil, errors.New("storageGiB must be between 1 and 1024")
		}
		if value := asString(parameters, "connectionClass"); value != "" && value != "small" && value != "standard" && value != "large" {
			return nil, errors.New("connectionClass is not published")
		}
		if value := asString(parameters, "backupClass"); value != "" && value != "pigsty-pitr" {
			return nil, errors.New("backupClass is not published")
		}
		if value := asString(parameters, "retentionClass"); value != "" && value != "standard" && value != "extended" {
			return nil, errors.New("retentionClass is not published")
		}
		if raw, present := parameters["extensions"]; present {
			values, ok := raw.([]any)
			if !ok || len(values) > 16 {
				return nil, errors.New("extensions must be a bounded list")
			}
			allowedExtensions := map[string]bool{"citext": true, "pg_trgm": true, "pgcrypto": true, "uuid-ossp": true, "vector": true}
			for _, value := range values {
				if extension, ok := value.(string); !ok || !allowedExtensions[extension] {
					return nil, errors.New("one or more PostgreSQL extensions are not published")
				}
			}
		}
	case "storage.volume.v1":
		size := intValue(parameters["sizeGiB"])
		if size < 1 {
			return nil, errors.New("sizeGiB must be positive")
		}
		if previous != nil && size < intValue(object(object(previous["spec"])["parameters"])["sizeGiB"]) {
			return nil, errors.New("volume shrink is not supported")
		}
	case "storage.bucket.v1":
		if visibility := asString(parameters, "visibility"); visibility != "" && visibility != "private" {
			return nil, errors.New("public buckets require a separate network publication binding")
		}
	case "registry.harbor.v1":
		if asString(parameters, "project") == "" || intValue(parameters["quotaGiB"]) < 1 || intValue(parameters["robotDurationDays"]) < 1 || intValue(parameters["robotDurationDays"]) > 365 {
			return nil, errors.New("Harbor requires project, positive quotaGiB and bounded robotDurationDays")
		}
	case "observability.grafana.v1":
		if parameters["datasourceRefs"] == nil || parameters["humanLogin"] == nil || parameters["identityUserRef"] == nil {
			return nil, errors.New("Grafana requires datasourceRefs, humanLogin and identityUserRef")
		}
	case "network.among-clusters.v1":
		if parameters["destinationClusterRefs"] == nil {
			return nil, errors.New("AmongClusters requires destinationClusterRefs")
		}
	case "integration.oauth.application.v1", "integration.mcp.managed.v1":
		if err := validateAudienceOrgRefs(parameters["audienceOrgRefs"]); err != nil {
			return nil, err
		}
		if serviceClass == "integration.oauth.application.v1" {
			redirects, redirectOK := parameters["redirectUris"].([]any)
			scopes, scopeOK := parameters["scopes"].([]any)
			if asString(parameters, "clientName") == "" || !redirectOK || len(redirects) < 1 || len(redirects) > 20 {
				return nil, errors.New("OAuth application requires clientName and 1 to 20 redirectUris")
			}
			if !scopeOK || len(scopes) < 1 || len(scopes) > 32 {
				return nil, errors.New("OAuth application requires 1 to 32 scopes")
			}
		} else {
			tools, toolsOK := parameters["tools"].([]any)
			meters, metersOK := parameters["meters"].(map[string]any)
			if !mcpServiceName.MatchString(asString(parameters, "serviceName")) {
				return nil, errors.New("managed MCP requires a valid serviceName")
			}
			if !toolsOK || len(tools) < 1 || len(tools) > 256 {
				return nil, errors.New("managed MCP requires 1 to 256 tool contracts")
			}
			if !metersOK || len(meters) < 1 || len(meters) > 32 {
				return nil, errors.New("managed MCP requires 1 to 32 unpriced meter contracts")
			}
		}
	}
	copySpec := map[string]any{}
	for key, value := range spec {
		copySpec[key] = value
	}
	copySpec["desiredState"], copySpec["parameters"] = desired, parameters
	if copySpec["labels"] == nil {
		copySpec["labels"] = map[string]any{}
	}
	return copySpec, nil
}

func validateAudienceOrgRefs(raw any) error {
	values, ok := raw.([]any)
	if !ok || len(values) < 1 || len(values) > 64 {
		return errors.New("audienceOrgRefs must be 1 to 64 unique non-admin organization references")
	}
	seen := map[string]bool{}
	for _, rawValue := range values {
		value, ok := rawValue.(string)
		if !ok || value == "admin" || !tenantName.MatchString(value) || seen[value] {
			return errors.New("audienceOrgRefs must be 1 to 64 unique non-admin organization references")
		}
		seen[value] = true
	}
	return nil
}

func provisioningIntent(tenant, name string, spec map[string]any) (map[string]any, error) {
	product, err := catalogEntry(asString(spec, "serviceClass"))
	if err != nil {
		return nil, err
	}
	bindings := []string{}
	for _, raw := range product["bindings"].([]any) {
		value := raw.(string)
		value = strings.ReplaceAll(strings.ReplaceAll(value, "{tenant}", tenant), "{name}", name)
		bindings = append(bindings, value)
	}
	intent := map[string]any{"adapter": product["adapter"], "accessUnit": product["accessUnit"], "bindings": bindings, "resourceRef": "service://" + tenant + "/" + name, "tenantRef": tenant, "desiredState": spec["desiredState"], "credentialMaterialReturned": false}
	if asString(spec, "serviceClass") == "compute.cloud-functions.v1" {
		params := object(spec["parameters"])
		if db := asString(params, "databaseInstance"); db != "" {
			intent["databaseRef"] = "service://" + tenant + "/" + db
		}
		if binding := asString(params, "runtimeBindingID"); binding != "" {
			intent["secretBindingRef"] = "binding://" + tenant + "/provider/" + binding
		}
		intent["registryRef"] = "service://" + tenant + "/" + asString(params, "registryInstance")
		intent["artifact"] = asString(params, "imageRepository") + "@" + asString(params, "imageDigest")
		intent["sourceRevision"] = params["sourceRevision"]
		intent["runtime"] = spec["planRef"]
		intent["provisioning"] = "preview-only"
	}
	return intent, nil
}
