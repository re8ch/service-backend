package authenticationcel

import (
	"reflect"
	"testing"
)

func agentTownCredentialClaims() map[string]any {
	c := releaseClaims()
	for k, v := range map[string]any{"repository": "8iops/agent-gitops", "repository_id": "1435935941", "repository_owner_id": "334604670", "repository_visibility": "public", "ref": "refs/heads/main", "runner_environment": "github-hosted", "event_name": "workflow_dispatch", "workflow_ref": "8iops/agent-gitops/.github/workflows/agent-town-codex-model-credential.yml@refs/heads/main", "environment": "re8ch-agent-town", "aud": "https://kube-api.re8ch.com/release-executor-agent-runtime", "sub": "repo:8iops@334604670/agent-gitops@1435935941:environment:re8ch-agent-town"} {
		c[k] = v
	}
	return c
}
func TestAgentTownCredentialExactIdentity(t *testing.T) {
	programs, mappings, audiences := compileConfiguration(t)
	c := agentTownCredentialClaims()
	if !accepted(programs, audiences, c) {
		t.Fatalf("credential producer denied gates=%v", gateResults(programs, c))
	}
	for name, want := range map[string]any{"username": "github-actions:credential-projector-agent-town-codex-aurora:123456", "groups": []string{"re8ch:credential-projector:agent-town-codex-aurora"}} {
		value, _, err := mappings[name].Eval(map[string]any{"claims": c})
		if err != nil {
			t.Fatal(err)
		}
		got, err := value.ConvertToNative(reflect.TypeOf(want))
		if err != nil || !reflect.DeepEqual(got, want) {
			t.Fatalf("%s mapped to %v; want %v", name, got, want)
		}
	}
}
func TestAgentTownCredentialRejectsOtherProducer(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	cases := map[string]string{"repository": "fork/agent-gitops", "repository_id": "1", "repository_owner_id": "1", "repository_visibility": "private", "ref": "refs/heads/topic", "runner_environment": "self-hosted", "event_name": "push", "workflow_ref": "8iops/agent-gitops/.github/workflows/static-release.yml@refs/heads/main", "environment": "release-executor-agent-runtime", "sub": "repo:8iops/agent-gitops:environment:other", "aud": "https://kube-api.re8ch.com/observer"}
	for k, v := range cases {
		t.Run(k, func(t *testing.T) {
			c := agentTownCredentialClaims()
			c[k] = v
			if accepted(programs, audiences, c) {
				t.Fatalf("unreviewed %s accepted gates=%v", k, gateResults(programs, c))
			}
		})
	}
	for k := range cases {
		t.Run("missing-"+k, func(t *testing.T) {
			c := agentTownCredentialClaims()
			delete(c, k)
			if accepted(programs, audiences, c) {
				t.Fatalf("missing %s accepted", k)
			}
		})
	}
}

func TestAgentTownCredentialRejectsLegacyAndOtherImmutableSubjects(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	for _, subject := range []string{
		"repo:8iops/agent-gitops:environment:re8ch-agent-town",
		"repo:8iops@1/agent-gitops@1435935941:environment:re8ch-agent-town",
		"repo:8iops@334604670/agent-gitops@1:environment:re8ch-agent-town",
		"repo:8iops@334604670/agent-gitops@1435935941:environment:other",
	} {
		c := agentTownCredentialClaims()
		c["sub"] = subject
		if accepted(programs, audiences, c) {
			t.Fatal("legacy or foreign immutable subject accepted")
		}
	}
}
