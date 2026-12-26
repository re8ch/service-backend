package main

import "testing"

func TestDiagnosticsOwnership(t *testing.T) {
	o := map[string]any{"controller": true, "uid": "aa", "kind": "ReplicaSet"}
	m := map[string]any{"ownerReferences": []any{o}}
	for _, tc := range []struct {
		kind, uid      string
		controller, ok bool
	}{{"ReplicaSet", "aa", true, true}, {"ReplicaSet", "aa", false, false}, {"Deployment", "aa", true, false}, {"ReplicaSet", "bb", true, false}, {"ReplicaSet", "", true, false}} {
		o["controller"] = tc.controller
		if ownedBy(m, tc.kind, map[string]bool{tc.uid: true}) != tc.ok {
			t.Fatal(tc)
		}
	}
	c := logCounts("secret\nERROR secret\n")
	if len(c) != 2 || c["lines"] != 2 || c["errorLines"] != 1 {
		t.Fatal(c)
	}
}
