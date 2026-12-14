package authenticationcel

import (
	"reflect"
	"testing"
)

func sirenCustomerReportClaims() map[string]any {
	c := releaseClaims()
	for k, v := range map[string]any{
		"repository": "siren-observer/observability-gitops", "repository_id": "1423312205", "repository_owner_id": "334604879",
		"workflow_ref": "siren-observer/observability-gitops/.github/workflows/siren-customer-observe.yml@refs/heads/main",
		"environment":  "siren-customer-report-re8ch", "aud": "https://kube-api.re8ch.com/siren-customer-report-re8ch",
	} {
		c[k] = v
	}
	return c
}

func TestSirenCustomerReportHasNoDeliveryWriterGroups(t *testing.T) {
	programs, mappings, audiences := compileConfiguration(t)
	for _, event := range []string{"schedule", "workflow_dispatch", "workflow_run"} {
		t.Run(event, func(t *testing.T) {
			c := sirenCustomerReportClaims()
			c["event_name"] = event
			if !accepted(programs, audiences, c) {
				t.Fatalf("exact reporting context denied: %v", gateResults(programs, c))
			}
			for name, expected := range map[string]any{"username": "siren-customer-report:re8ch", "groups": []string{}} {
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

func TestSirenCustomerReportRejectsOtherContexts(t *testing.T) {
	programs, _, audiences := compileConfiguration(t)
	for name, changes := range map[string]map[string]any{
		"private": {"repository_visibility": "private"}, "other-repository": {"repository": "attacker/fork"},
		"other-repo-id": {"repository_id": "999"}, "other-owner-id": {"repository_owner_id": "999"},
		"feature-ref": {"ref": "refs/heads/feature"}, "self-hosted": {"runner_environment": "self-hosted"},
		"pull-request": {"event_name": "pull_request"}, "pull-request-target": {"event_name": "pull_request_target"}, "push": {"event_name": "push"},
		"other-workflow":     {"workflow_ref": "siren-observer/observability-gitops/.github/workflows/static-release.yml@refs/heads/main"},
		"writer-environment": {"environment": "release-executor-observability-metering"},
		"writer-audience":    {"aud": "https://kube-api.re8ch.com/release-executor-observability-metering"},
		"pillars-audience":   {"aud": "https://kube-api.re8ch.com/release-customer-report-re8ch"},
		"pillars-workflow":   {"repository": "pillars-infra/network-gitops", "repository_id": "1435935851", "repository_owner_id": "334604858", "workflow_ref": "pillars-infra/network-gitops/.github/workflows/customer-usage.yml@refs/heads/main"},
	} {
		t.Run(name, func(t *testing.T) {
			c := sirenCustomerReportClaims()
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
			c := sirenCustomerReportClaims()
			delete(c, missing)
			if accepted(programs, audiences, c) {
				t.Fatal("missing boundary accepted")
			}
		})
	}
}
