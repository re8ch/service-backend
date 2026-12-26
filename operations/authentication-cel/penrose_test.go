package authenticationcel

import (
	"reflect"
	"testing"
)

func TestPenroseIsolation(t *testing.T) {
	programs, mappings, audiences := compileConfiguration(t)
	c := releaseClaims()
	for k, v := range map[string]string{
		"repository": "siren-observer/penrose", "repository_id": "1505350121", "repository_owner_id": "334604879",
		"repository_visibility": "private", "environment": "release-executor-scheduling",
		"workflow_ref": "siren-observer/penrose/.github/workflows/scheduling.yml@refs/heads/main",
		"aud":          "https://kube-api.re8ch.com/release-executor-scheduling",
		"sub":          "repo:siren-observer/penrose:environment:release-executor-scheduling",
	} {
		c[k] = v
	}
	if !accepted(programs, audiences, c) {
		t.Fatal(gateResults(programs, c))
	}
	for k, want := range map[string]any{"groups": []string{"re8ch:release-executor:scheduling"}, "username": "github-actions:release-executor-scheduling:123456"} {
		v, _, err := mappings[k].Eval(map[string]any{"claims": c})
		if err != nil {
			t.Fatal(err)
		}
		got, err := v.ConvertToNative(reflect.TypeOf(want))
		if err != nil || !reflect.DeepEqual(got, want) {
			t.Fatal(k, got)
		}
	}
	for key, value := range map[string]string{"repository": "other", "repository_id": "0", "repository_owner_id": "0", "ref": "refs/heads/other", "ref_protected": "false", "repository_visibility": "public", "workflow_ref": "other", "event_name": "push", "environment": "other", "runner_environment": "self-hosted", "aud": "https://kube-api.re8ch.com/release-executor-tenant-runtime"} {
		old := c[key]
		c[key] = value
		if accepted(programs, audiences, c) {
			t.Error(key)
		}
		c[key] = old
	}
}
