package main

import (
	"path/filepath"
	"strings"
	"testing"
)

func TestServiceStateParityAndIdempotency(t *testing.T) {
	s := testServer(t)
	var err error
	s.ledger, err = openLedger(filepath.Join(t.TempDir(), "tenant-services.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { s.ledger.Close() })
	spec := map[string]any{"serviceClass": "storage.volume.v1", "planRef": "rbd", "regionRef": "loudi", "parameters": map[string]any{"sizeGiB": float64(10)}, "labels": map[string]any{"note": "中文"}}
	preview, err := s.instancePlan("acme", "volume-one", spec)
	if err != nil {
		t.Fatal(err)
	}
	if preview["requestHash"] != "sha256:6980fc71973063101862151862653b966a6a88cbdb5b6d65fd20fca55f239573" {
		t.Fatalf("canonical hash diverged from Python: %v", preview["requestHash"])
	}
	first, err := s.instanceMutate("acme", "volume-one", spec, "stable-key-1", "create")
	if err != nil {
		t.Fatal(err)
	}
	if first["state"] != "Provisioning" {
		t.Fatal("wrong provision state")
	}
	replay, err := s.instanceMutate("acme", "volume-one", spec, "stable-key-1", "create")
	if err != nil || replay["idempotentReplay"] != true {
		t.Fatalf("idempotent replay failed: %v %v", replay, err)
	}
	other := map[string]any{"serviceClass": "storage.volume.v1", "planRef": "rbd", "regionRef": "loudi", "parameters": map[string]any{"sizeGiB": float64(20)}}
	if _, err = s.instanceMutate("acme", "volume-one", other, "stable-key-1", "update"); err == nil {
		t.Fatal("idempotency key reused for a different request")
	}
	if _, err = s.instanceGet("other", "service://acme/volume-one"); err == nil {
		t.Fatal("cross-tenant service read succeeded")
	}
	if _, err = s.instanceMutate("acme", "volume-one", map[string]any{"serviceClass": "storage.volume.v1", "planRef": "rbd", "regionRef": "loudi", "parameters": map[string]any{"sizeGiB": float64(1)}}, "stable-key-2", "update"); err == nil {
		t.Fatal("volume shrink accepted")
	}
}

func TestIntegrationCompatibilitySpecs(t *testing.T) {
	oauth := map[string]any{"serviceClass": "integration.oauth.application.v1", "planRef": "public-pkce", "regionRef": "global", "parameters": map[string]any{
		"clientName": "Acme tools", "redirectUris": []any{"https://acme.example/callback"}, "scopes": []any{"openid"}, "audienceOrgRefs": []any{"acme"},
	}}
	if _, err := checkedSpec(oauth, nil); err != nil {
		t.Fatal(err)
	}
	mcp := map[string]any{"serviceClass": "integration.mcp.managed.v1", "planRef": "signed-image", "regionRef": "global", "parameters": map[string]any{
		"serviceName": "acme-tools", "audienceOrgRefs": []any{"acme", "personal-harry"}, "tools": []any{map[string]any{"name": "acme_tools_query"}}, "meters": map[string]any{"requests": "request"},
	}}
	if _, err := checkedSpec(mcp, nil); err != nil {
		t.Fatal(err)
	}
	object(mcp["parameters"])["audienceOrgRefs"] = []any{"admin"}
	if _, err := checkedSpec(mcp, nil); err == nil {
		t.Fatal("admin audience must be rejected")
	}
}

func TestServiceOperationsSurviveAdditiveSchema(t *testing.T) {
	s := testServer(t)
	var err error
	s.ledger, err = openLedger(filepath.Join(t.TempDir(), "expanded-operations.db"))
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { s.ledger.Close() })
	if _, err := s.ledger.Exec(`ALTER TABLE operations ADD COLUMN actor_subject TEXT NOT NULL DEFAULT ''`); err != nil {
		t.Fatal(err)
	}
	spec := map[string]any{"serviceClass": "storage.volume.v1", "planRef": "rbd", "regionRef": "loudi", "parameters": map[string]any{"sizeGiB": float64(10)}}
	first, err := s.instanceMutate("acme", "volume-expanded", spec, "expanded-schema-key", "create")
	if err != nil {
		t.Fatal(err)
	}
	operation, err := s.operationGet("acme", asString(first, "operationId"))
	if err != nil || operation["resource_ref"] != "service://acme/volume-expanded" {
		t.Fatalf("expanded-schema operation lookup: %v %v", operation, err)
	}
	replay, err := s.instanceMutate("acme", "volume-expanded", spec, "expanded-schema-key", "create")
	if err != nil || replay["idempotentReplay"] != true || replay["operationId"] != first["operationId"] {
		t.Fatalf("expanded-schema replay: %v %v", replay, err)
	}
}

func TestFunctionRevisionPreview(t *testing.T) {
	s := testServer(t)
	params := map[string]any{"imageRepository": "payment-registry-api", "registryInstance": "functions", "imageDigest": "sha256:" + strings.Repeat("a", 64), "sourceRevision": strings.Repeat("b", 40)}
	spec := map[string]any{"serviceClass": "compute.cloud-functions.v1", "planRef": "standalone-http", "regionRef": "global", "parameters": params}
	plan, err := s.instancePlan("re8ch", "payments", spec)
	if err != nil {
		t.Fatal(err)
	}
	intent := object(plan["intent"])
	if intent["registryRef"] != "service://re8ch/functions" || intent["artifact"] != "payment-registry-api@"+params["imageDigest"].(string) || intent["provisioning"] != "preview-only" {
		t.Fatal(intent)
	}
	if _, err = s.instanceMutate("re8ch", "payments", spec, "preview-01", "create"); err == nil {
		t.Fatal("allowed mutation")
	}
	if providerBacked["compute.cloud-functions.v1"] {
		t.Fatal("unverified adapter advertised")
	}
	params["databaseInstance"] = "pg-billing"
	params["runtimeBindingID"] = strings.Repeat("c", 32)
	bound, err := s.instancePlan("re8ch", "payments", spec)
	if err != nil {
		t.Fatal(err)
	}
	refs := object(bound["intent"])
	if refs["databaseRef"] != "service://re8ch/pg-billing" || refs["secretBindingRef"] != "binding://re8ch/provider/"+strings.Repeat("c", 32) {
		t.Fatal(refs)
	}
	for key, value := range map[string]string{"databaseInstance": "admin/billing", "runtimeBindingID": "binding://admin/provider/key", "imageDigest": "latest", "registryInstance": "service://admin/repo", "sourceRevision": "master", "imageRepository": "other/project", "token": "invalid"} {
		old := params[key]
		params[key] = value
		if _, err = s.instancePlan("re8ch", "payments", spec); err == nil {
			t.Errorf("accepted %s", key)
		}
		if old == nil {
			delete(params, key)
		} else {
			params[key] = old
		}
	}
}
