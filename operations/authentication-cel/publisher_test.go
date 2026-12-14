package authenticationcel

import (
	"reflect"
	"testing"
)

func storagePublisherClaims() map[string]any {
	claims := releaseClaims()
	for key, value := range map[string]any{
		"repository": "strata-silica/storage-gitops", "repository_id": "1440886799", "repository_owner_id": "334604832",
		"repository_visibility": "public", "ref": "refs/heads/main", "runner_environment": "github-hosted",
		"event_name": "workflow_dispatch", "workflow_ref": "strata-silica/storage-gitops/.github/workflows/ceph-shadow-compile.yml@refs/heads/main",
		"environment": "release-ceph-compiler", "aud": "https://kube-api.re8ch.com/release-artifact-publisher",
		"sub": "repo:strata-silica/storage-gitops:environment:release-ceph-compiler",
	} {
		claims[key] = value
	}
	return claims
}

func TestStoragePublisherExactCloudRoute(t *testing.T) {
	programs, mappings, audiences := compileConfiguration(t)
	claims := storagePublisherClaims()
	if !accepted(programs, audiences, claims) {
		t.Fatalf("publisher denied; gates=%v", gateResults(programs, claims))
	}
	for name, expected := range map[string]any{
		"username": "github-actions:release-artifact-publisher:123456",
		"groups":   []string{"re8ch:release-artifact-publisher"},
	} {
		value, _, err := mappings[name].Eval(map[string]any{"claims": claims})
		if err != nil {
			t.Fatal(err)
		}
		actual, err := value.ConvertToNative(reflect.TypeOf(expected))
		if err != nil || !reflect.DeepEqual(actual, expected) {
			t.Fatalf("%s mapping %v; want %v (%v)", name, actual, expected, err)
		}
	}
}

func TestStoragePublisherRejectsUnreviewedBoundaries(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	cases := []struct {
		key   string
		value any
	}{
		{"repository", "fork/storage-gitops"}, {"repository_id", "1"}, {"repository_owner_id", "1"},
		{"repository_visibility", "private"}, {"repository_visibility", "internal"}, {"ref", "refs/heads/topic"},
		{"ref", "refs/pull/1/merge"}, {"runner_environment", "self-hosted"}, {"event_name", "pull_request"},
		{"event_name", "pull_request_target"}, {"event_name", "push"}, {"event_name", "schedule"},
		{"workflow_ref", "strata-silica/storage-gitops/.github/workflows/other.yml@refs/heads/main"},
		{"workflow_ref", "strata-silica/storage-gitops/.github/workflows/ceph-shadow-compile.yml@refs/heads/topic"},
		{"environment", "production"}, {"aud", "https://kube-api.re8ch.com/observer"},
		{"aud", "https://kube-api.re8ch.com/release-executor-ceph-infra"},
	}
	for _, tc := range cases {
		t.Run(tc.key+"="+tc.value.(string), func(t *testing.T) {
			claims := storagePublisherClaims()
			claims[tc.key] = tc.value
			if accepted(programs, audiences, claims) {
				t.Fatalf("unreviewed claim accepted; gates=%v", gateResults(programs, claims))
			}
		})
	}
	for _, missing := range []string{"repository", "repository_id", "repository_owner_id", "repository_visibility", "ref", "runner_environment", "event_name", "workflow_ref", "environment", "aud"} {
		t.Run("missing-"+missing, func(t *testing.T) {
			claims := storagePublisherClaims()
			delete(claims, missing)
			if accepted(programs, audiences, claims) {
				t.Fatal("missing boundary accepted")
			}
		})
	}
}
