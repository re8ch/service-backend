package authenticationcel

import (
	"os"
	"reflect"
	"testing"

	"github.com/google/cel-go/cel"
	"github.com/google/cel-go/common/types"
	"sigs.k8s.io/yaml"
)

// Match Kubernetes v1.33.1's actual CEL implementation version, not a string
// rewrite of its expressions: https://github.com/kubernetes/kubernetes/blob/v1.33.1/go.mod
type authenticationConfig struct {
	JWT []struct {
		Issuer struct {
			URL       string   `json:"url"`
			Audiences []string `json:"audiences"`
		} `json:"issuer"`
		Rules []struct {
			Expression string `json:"expression"`
		} `json:"claimValidationRules"`
		Mappings map[string]struct {
			Expression string `json:"expression"`
		} `json:"claimMappings"`
	} `json:"jwt"`
}

func compileConfiguration(t *testing.T) ([]cel.Program, map[string]cel.Program, []string) {
	t.Helper()
	path := os.Getenv("AUTHENTICATION_CONFIG_FIXTURE")
	if path == "" {
		path = "../../clusters/re8ch/components/ops/dex-dual-issuer-authentication.yaml"
	}
	raw, err := os.ReadFile(path)
	if err != nil {
		t.Fatal(err)
	}
	var config authenticationConfig
	if err = yaml.Unmarshal(raw, &config); err != nil {
		t.Fatal(err)
	}
	env, err := cel.NewEnv(cel.Variable("claims", cel.DynType))
	if err != nil {
		t.Fatal(err)
	}
	compile := func(expression string) cel.Program {
		ast, issues := env.Compile(expression)
		if issues.Err() != nil {
			t.Fatal(issues.Err())
		}
		program, err := env.Program(ast)
		if err != nil {
			t.Fatal(err)
		}
		return program
	}
	for _, jwt := range config.JWT {
		if jwt.Issuer.URL != "https://token.actions.githubusercontent.com" {
			continue
		}
		if len(jwt.Rules) < 3 {
			t.Fatalf("expected at least the three authorization gates, got %d", len(jwt.Rules))
		}
		programs := make([]cel.Program, len(jwt.Rules))
		for i, rule := range jwt.Rules {
			programs[i] = compile(rule.Expression)
		}
		mappings := map[string]cel.Program{}
		for _, name := range []string{"username", "groups"} {
			mappings[name] = compile(jwt.Mappings[name].Expression)
		}
		return programs, mappings, jwt.Issuer.Audiences
	}
	t.Fatal("GitHub issuer missing")
	return nil, nil, nil
}

func releaseClaims() map[string]any {
	return map[string]any{
		"iss":        "https://token.actions.githubusercontent.com",
		"sub":        "repo:re8ch/service-backend:environment:release-executor-auth-gateway",
		"repository": "re8ch/service-backend", "repository_id": "1367237854", "repository_owner_id": "283958313",
		"repository_visibility": "public", "ref": "refs/heads/main", "ref_type": "branch", "ref_protected": "true",
		"workflow_ref":       "re8ch/service-backend/.github/workflows/auth-gateway-runtime-release.yml@refs/heads/main",
		"runner_environment": "github-hosted", "event_name": "workflow_dispatch",
		"environment": "release-executor-auth-gateway", "aud": "https://kube-api.re8ch.com/release-executor-auth-gateway",
		"run_id": "123456", "run_attempt": "1", "actor_id": "61690719", "actor": "fixture",
		"sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "workflow_sha": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
	}
}

func gateResults(programs []cel.Program, claims map[string]any) []bool {
	results := make([]bool, len(programs))
	for i, program := range programs {
		value, _, err := program.Eval(map[string]any{"claims": claims})
		results[i] = err == nil && value == types.True
	}
	return results
}

func accepted(programs []cel.Program, audiences []string, claims map[string]any) bool {
	audience := false
	for _, allowed := range audiences {
		audience = audience || claims["aud"] == allowed
	}
	if !audience {
		return false
	}
	for _, result := range gateResults(programs, claims) {
		if !result {
			return false
		}
	}
	return true
}

func TestAuthGatewayReleaseRoute(t *testing.T) {
	programs, mappings, audiences := compileConfiguration(t)
	claims := releaseClaims()
	if !accepted(programs, audiences, claims) {
		t.Fatalf("exact release denied; independent AND gates: %v", gateResults(programs, claims))
	}
	for name, expected := range map[string]any{
		"username": "github-actions:release-executor-auth-gateway:123456",
		"groups":   []string{"re8ch:release-executor:auth-gateway"},
	} {
		value, _, err := mappings[name].Eval(map[string]any{"claims": claims})
		if err != nil {
			t.Fatal(err)
		}
		actual, err := value.ConvertToNative(reflect.TypeOf(expected))
		if err != nil || !reflect.DeepEqual(actual, expected) {
			t.Fatalf("%s mapping = %v; want %v (%v)", name, actual, expected, err)
		}
	}
}

func TestAuthGatewayReleaseRejectsUnreviewedClaims(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	for name, changes := range map[string]map[string]any{
		"wrong-repository-name":    {"repository": "attacker/fork"},
		"wrong-repository-id":      {"repository_id": "999"},
		"wrong-owner-id":           {"repository_owner_id": "999"},
		"private-wrong-repository": {"repository_visibility": "private", "repository": "attacker/fork", "repository_id": "999"},
		"private-visibility":       {"repository_visibility": "private"},
		"wrong-environment":        {"environment": "production"},
		"wrong-audience":           {"aud": "https://kube-api.re8ch.com/release-executor-agent-runtime"},
		"observer-audience":        {"aud": "https://kube-api.re8ch.com/observer"},
		"unknown-audience":         {"aud": "https://unreviewed.invalid"},
		"fork-pull-request":        {"event_name": "pull_request", "ref": "refs/pull/1/merge", "repository_id": "999"},
		"pull-request-target":      {"event_name": "pull_request_target"},
		"push":                     {"event_name": "push"}, "schedule": {"event_name": "schedule"},
		"self-hosted":        {"runner_environment": "self-hosted"},
		"wrong-workflow":     {"workflow_ref": "re8ch/service-backend/.github/workflows/tenant-release.yml@refs/heads/main"},
		"wrong-workflow-ref": {"workflow_ref": "re8ch/service-backend/.github/workflows/auth-gateway-runtime-release.yml@refs/heads/feature"},
		"wrong-ref":          {"ref": "refs/heads/feature"},
	} {
		t.Run(name, func(t *testing.T) {
			claims := releaseClaims()
			for key, value := range changes {
				claims[key] = value
			}
			if accepted(programs, audiences, claims) {
				t.Fatalf("unreviewed claims accepted; gates %v", gateResults(programs, claims))
			}
		})
	}
	for _, missing := range []string{"repository_id", "repository_owner_id", "repository", "ref", "workflow_ref", "runner_environment", "event_name", "environment", "aud"} {
		t.Run("missing-"+missing, func(t *testing.T) {
			claims := releaseClaims()
			delete(claims, missing)
			if accepted(programs, audiences, claims) {
				t.Fatal("missing boundary claim accepted")
			}
		})
	}
}

func TestExistingReviewedReleaseRoutesRemainAccepted(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	for name, changes := range map[string]map[string]any{
		"observer": {
			"workflow_ref": "re8ch/service-backend/.github/workflows/node-contract-observer.yml@refs/heads/main",
			"environment":  "cluster-observation", "aud": "https://kube-api.re8ch.com/observer",
		},
		"main-domain": {
			"workflow_ref": "re8ch/service-backend/.github/workflows/main-domain-release.yml@refs/heads/main",
			"environment":  "release-executor-data-storage", "aud": "https://kube-api.re8ch.com/release-executor-data-storage",
		},
		"external-agent-runtime": {
			"repository": "8iops/agent-gitops", "repository_id": "1435935941", "repository_owner_id": "334604670",
			"workflow_ref": "8iops/agent-gitops/.github/workflows/static-release.yml@refs/heads/main",
			"environment":  "release-executor-agent-runtime", "aud": "https://kube-api.re8ch.com/release-executor-agent-runtime",
		},
	} {
		t.Run(name, func(t *testing.T) {
			claims := releaseClaims()
			for key, value := range changes {
				claims[key] = value
			}
			if !accepted(programs, audiences, claims) {
				t.Fatalf("existing reviewed route denied; gates %v", gateResults(programs, claims))
			}
		})
	}
}

func TestInvitedStoragePublisherTrust(t *testing.T) {
	programs, mappings, audiences := compileConfiguration(t)
	base := func() map[string]any {
		claims := releaseClaims()
		for key, value := range map[string]any{
			"repository": "strata-silica/storage-gitops", "repository_id": "1440886799", "repository_owner_id": "334604832",
			"workflow_ref": "strata-silica/storage-gitops/.github/workflows/storage-static-release.yml@refs/heads/main",
			"environment":  "release-executor-data-storage", "aud": "https://kube-api.re8ch.com/release-executor-data-storage",
			"sub": "repo:strata-silica/storage-gitops:environment:release-executor-data-storage",
		} {
			claims[key] = value
		}
		return claims
	}
	if !accepted(programs, audiences, base()) {
		t.Fatalf("invited publisher denied: %v", gateResults(programs, base()))
	}
	groups, _, err := mappings["groups"].Eval(map[string]any{"claims": base()})
	if err != nil {
		t.Fatal(err)
	}
	actual, err := groups.ConvertToNative(reflect.TypeOf([]string{}))
	if err != nil || !reflect.DeepEqual(actual, []string{"strata-silica:storage-publisher:re8ch"}) {
		t.Fatalf("publisher must receive only its supplier installation group: %v (%v)", groups, err)
	}
	for key, value := range map[string]any{
		"repository_id": "999", "repository_owner_id": "999", "repository": "attacker/fork",
		"workflow_ref": "strata-silica/storage-gitops/.github/workflows/validate.yml@refs/heads/main",
		"environment":  "release-executor-ceph-runtime", "aud": "https://kube-api.re8ch.com/release-executor-ceph-runtime",
		"ref": "refs/heads/feature", "event_name": "pull_request_target", "runner_environment": "self-hosted",
	} {
		t.Run(key, func(t *testing.T) {
			claims := base()
			claims[key] = value
			if accepted(programs, audiences, claims) {
				t.Fatalf("uninvited storage identity accepted for %s", key)
			}
		})
	}
}
