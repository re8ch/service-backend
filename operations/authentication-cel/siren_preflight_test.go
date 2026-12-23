package authenticationcel

import (
	"reflect"
	"slices"
	"testing"
)

func TestSirenPreflightRequiresExactPublisherRevision(t *testing.T) {
	gates, mappings, audiences := compileConfiguration(t)
	const rev = "90c177612a8baa781615604c91a97d8f46f24506"
	const group = "re8ch:release-executor:siren-preflight"
	claims := releaseClaims()
	claims["repository"] = "biziops/identity-gitops"
	claims["repository_id"] = "1423312101"
	claims["repository_owner_id"] = "334604683"
	claims["sub"] = "repo:biziops/identity-gitops:environment:release-executor-identity-access"
	claims["workflow_ref"] = "biziops/identity-gitops/.github/workflows/static-release.yml@refs/heads/main"
	claims["environment"] = "release-executor-identity-access"
	claims["aud"] = "https://kube-api.re8ch.com/release-executor-identity-access"
	claims["sha"], claims["workflow_sha"] = rev, rev
	groups := func() []string {
		value, _, err := mappings["groups"].Eval(map[string]any{"claims": claims})
		if err != nil {
			t.Fatal(err)
		}
		native, err := value.ConvertToNative(reflect.TypeOf([]string{}))
		if err != nil {
			t.Fatal(err)
		}
		return native.([]string)
	}
	if !accepted(gates, audiences, claims) || !slices.Equal(groups(), []string{"re8ch:release-executor:identity-access", group}) {
		t.Fatalf("expected reviewed publisher only: %v %v", gateResults(gates, claims), groups())
	}
	for key, wrong := range map[string]string{
		"repository_id": "1", "repository_owner_id": "1", "repository": "other/identity-gitops",
		"workflow_ref": "other", "environment": "other", "event_name": "push", "ref": "refs/heads/other",
		"runner_environment": "self-hosted", "sha": "other", "workflow_sha": "other", "repository_visibility": "private",
	} {
		old := claims[key]
		claims[key] = wrong
		if slices.Contains(groups(), group) {
			t.Fatalf("allowed changed %s", key)
		}
		claims[key] = old
	}
	for _, key := range []string{"sha", "workflow_sha"} {
		delete(claims, key)
		if !slices.Equal(groups(), []string{"re8ch:release-executor:identity-access"}) {
			t.Fatalf("unexpected groups for missing %s", key)
		}
		claims[key] = rev
	}
	claims["sha"], claims["workflow_sha"] = "another", "another"
	if slices.Contains(groups(), group) {
		t.Fatal("unreviewed main revision")
	}
	claims["sha"], claims["workflow_sha"] = rev, rev
	claims["workflow_ref"] = "biziops/identity-gitops/.github/workflows/identity-access-reconcile.yml@refs/heads/main"
	claims["environment"] = "release-reconciler-identity-access"
	claims["aud"] = "https://kube-api.re8ch.com/release-reconciler-identity-access"
	if slices.Contains(groups(), group) {
		t.Fatal("reconciler must never obtain preflight access")
	}
}
