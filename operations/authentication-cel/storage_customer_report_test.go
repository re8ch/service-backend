package authenticationcel

import (
	"reflect"
	"testing"
)

const storageReportAudience = "https://kube-api.re8ch.com/release-customer-report-re8ch-storage"

func storageReportClaims() map[string]any {
	c := releaseClaims()
	for k, v := range map[string]any{
		"repository": "strata-silica/storage-gitops", "repository_id": "1440886799", "repository_owner_id": "334604832",
		"workflow_ref": "strata-silica/storage-gitops/.github/workflows/customer-usage.yml@refs/heads/main",
		"environment":  "release-customer-report-re8ch", "aud": storageReportAudience,
	} {
		c[k] = v
	}
	return c
}

func TestStorageCustomerReportIsReadOnlyIdentity(t *testing.T) {
	programs, mappings, audiences := compileConfiguration(t)
	for _, event := range []string{"schedule", "workflow_dispatch", "workflow_run"} {
		t.Run(event, func(t *testing.T) {
			c := storageReportClaims()
			c["event_name"] = event
			if !accepted(programs, audiences, c) {
				t.Fatalf("exact storage reporting context denied: %v", gateResults(programs, c))
			}
			for name, expected := range map[string]any{"username": "strata-storage-customer-report:re8ch", "groups": []string{}} {
				value, _, err := mappings[name].Eval(map[string]any{"claims": c})
				if err != nil {
					t.Fatal(err)
				}
				got, err := value.ConvertToNative(reflect.TypeOf(expected))
				if err != nil || !reflect.DeepEqual(got, expected) {
					t.Fatalf("%s = %v, wanted %v (%v)", name, got, expected, err)
				}
			}
		})
	}
}

func TestStorageCustomerReportRejectsOtherContexts(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	for name, changes := range map[string]map[string]any{
		"private": {"repository_visibility": "private"}, "other-repository": {"repository": "attacker/fork"},
		"other-repo-id": {"repository_id": "999"}, "other-owner-id": {"repository_owner_id": "999"},
		"feature-ref": {"ref": "refs/heads/feature"}, "self-hosted": {"runner_environment": "self-hosted"},
		"pull-request": {"event_name": "pull_request"}, "push": {"event_name": "push"},
		"other-workflow":    {"workflow_ref": "strata-silica/storage-gitops/.github/workflows/ceph-static-release.yml@refs/heads/main"},
		"other-environment": {"environment": "release-executor-ceph-infra"},
		"pillars-audience":  {"aud": "https://kube-api.re8ch.com/release-customer-report-re8ch"},
		"pillars-repository": {"repository": "pillars-infra/network-gitops", "repository_id": "1435935851", "repository_owner_id": "334604858",
			"workflow_ref": "pillars-infra/network-gitops/.github/workflows/customer-usage.yml@refs/heads/main"},
	} {
		t.Run(name, func(t *testing.T) {
			c := storageReportClaims()
			for k, v := range changes {
				c[k] = v
			}
			if accepted(programs, audiences, c) {
				t.Fatalf("unexpectedly accepted %s", name)
			}
		})
	}
	for _, missing := range []string{"repository_visibility", "repository", "repository_id", "repository_owner_id", "ref", "runner_environment", "workflow_ref", "event_name", "environment", "aud"} {
		t.Run("missing-"+missing, func(t *testing.T) {
			c := storageReportClaims()
			delete(c, missing)
			if accepted(programs, audiences, c) {
				t.Fatal("missing boundary accepted")
			}
		})
	}
}
