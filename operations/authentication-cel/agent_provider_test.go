package authenticationcel

import (
	"reflect"
	"testing"
)

func agentProviderClaims(workflow string) map[string]any {
	c := releaseClaims()
	c["repository"] = "8iops/agent-gitops"
	c["repository_id"] = "1435935941"
	c["repository_owner_id"] = "334604670"
	c["sub"] = "repo:8iops/agent-gitops:environment:release-executor-agent-runtime"
	c["workflow_ref"] = "8iops/agent-gitops/.github/workflows/" + workflow + "@refs/heads/main"
	c["environment"] = "release-executor-agent-runtime"
	c["aud"] = "https://kube-api.re8ch.com/release-executor-agent-runtime"
	return c
}
func TestAgentProviderExactWorkflowRoutes(t *testing.T) {
	programs, mappings, audiences := compileConfiguration(t)
	for _, workflow := range []string{"static-release.yml", "litellm-openai-provider-credentials.yml"} {
		t.Run(workflow, func(t *testing.T) {
			claims := agentProviderClaims(workflow)
			if !accepted(programs, audiences, claims) {
				t.Fatalf("exact existing workflow denied: %v", gateResults(programs, claims))
			}
			for name, expected := range map[string]any{"username": "github-actions:release-executor-agent-runtime:123456", "groups": []string{"re8ch:release-executor:agent-runtime"}} {
				value, _, err := mappings[name].Eval(map[string]any{"claims": claims})
				if err != nil {
					t.Fatal(err)
				}
				got, err := value.ConvertToNative(reflect.TypeOf(expected))
				if err != nil || !reflect.DeepEqual(got, expected) {
					t.Fatalf("unexpected %s mapping: %v (%v)", name, got, err)
				}
			}
		})
	}
}
func TestAgentProviderUnreviewedClaimsRemainDenied(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	for name, change := range map[string]map[string]any{
		"repository": {"repository": "attacker/fork"}, "repository-id": {"repository_id": "999"}, "owner-id": {"repository_owner_id": "999"},
		"branch": {"ref": "refs/heads/unreviewed"}, "workflow": {"workflow_ref": "8iops/agent-gitops/.github/workflows/unreviewed.yml@refs/heads/main"},
		"workflow-branch": {"workflow_ref": "8iops/agent-gitops/.github/workflows/litellm-openai-provider-credentials.yml@refs/heads/unreviewed"},
		"environment":     {"environment": "release-executor-platform-root"}, "audience": {"aud": "https://kube-api.re8ch.com/release-executor-platform-root"},
		"event": {"event_name": "push"},
	} {
		t.Run(name, func(t *testing.T) {
			c := agentProviderClaims("litellm-openai-provider-credentials.yml")
			for k, v := range change {
				c[k] = v
			}
			if accepted(programs, audiences, c) {
				t.Fatal("unreviewed boundary accepted")
			}
		})
	}
	for _, missing := range []string{"repository", "repository_id", "repository_owner_id", "ref", "workflow_ref", "environment", "aud", "event_name", "runner_environment", "repository_visibility"} {
		t.Run("missing-"+missing, func(t *testing.T) {
			c := agentProviderClaims("litellm-openai-provider-credentials.yml")
			delete(c, missing)
			if accepted(programs, audiences, c) {
				t.Fatal("missing boundary accepted")
			}
		})
	}
}

// This change inherits existing runner/visibility policy; it does not silently tighten it.
func TestAgentProviderRunnerVisibilityMatchesExistingStaticRoute(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	for _, change := range []map[string]any{{"runner_environment": "self-hosted"}, {"repository_visibility": "private"}} {
		old := agentProviderClaims("static-release.yml")
		current := agentProviderClaims("litellm-openai-provider-credentials.yml")
		for k, v := range change {
			old[k] = v
			current[k] = v
		}
		if accepted(programs, audiences, old) != accepted(programs, audiences, current) {
			t.Fatal("new workflow changed existing runner/visibility decision")
		}
	}
}
