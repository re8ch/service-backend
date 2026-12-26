package authenticationcel

import (
	"encoding/json"
	"github.com/google/cel-go/cel"
	"github.com/google/cel-go/common/types"
	"os"
	"sigs.k8s.io/yaml"
	"strings"
	"testing"
)

// Execute the actual admission expressions, not a hand-translated allowlist.
func TestEightiBootstrapExactAdmission(t *testing.T) {
	raw, e := os.ReadFile("../releases/platform-bootstrap-seed-release/main-tenant-runtime-platform-bootstrap-admission/resources.yaml")
	if e != nil {
		t.Fatal(e)
	}
	var policy struct {
		Spec struct {
			Validations []struct {
				Expression string `json:"expression"`
			} `json:"validations"`
		} `json:"spec"`
	}
	if e = yaml.Unmarshal([]byte(strings.Split(string(raw), "\n---")[0]), &policy); e != nil {
		t.Fatal(e)
	}
	env, e := cel.NewEnv(cel.Variable("object", cel.DynType))
	if e != nil {
		t.Fatal(e)
	}
	programs := []cel.Program{}
	for _, v := range policy.Spec.Validations {
		a, issues := env.Compile(v.Expression)
		if issues.Err() != nil {
			t.Fatal(issues.Err())
		}
		p, e := env.Program(a)
		if e != nil {
			t.Fatal(e)
		}
		programs = append(programs, p)
	}
	raw, e = os.ReadFile("../releases/tenant-platform-bootstrap/eighti-runtime-exact-access/resources.yaml")
	if e != nil {
		t.Fatal(e)
	}
	objects := []map[string]any{}
	for _, part := range strings.Split(string(raw), "\n---") {
		var obj map[string]any
		if e = yaml.Unmarshal([]byte(part), &obj); e != nil {
			t.Fatal(e)
		}
		objects = append(objects, obj)
	}
	allowed := func(o map[string]any) bool {
		for _, p := range programs {
			v, _, e := p.Eval(map[string]any{"object": o})
			if e != nil || v != types.True {
				return false
			}
		}
		return true
	}
	clone := func(o map[string]any) map[string]any {
		b, _ := json.Marshal(o)
		var v map[string]any
		_ = json.Unmarshal(b, &v)
		return v
	}
	for _, obj := range objects {
		if !allowed(obj) {
			t.Fatalf("reviewed %s refused", obj["kind"])
		}
		bad := clone(obj)
		bad["metadata"].(map[string]any)["namespace"] = "foreign"
		if allowed(bad) {
			t.Fatal("foreign namespace allowed")
		}
	}
	// Legacy positive fixtures must remain admitted after introducing a new profile.
	legacyRaw, err := os.ReadFile("../releases/tenant-platform-bootstrap/doubao-auth-exact-access/resources.yaml")
	if err != nil {
		t.Fatal(err)
	}
	for _, part := range strings.Split(string(legacyRaw), "\n---") {
		var legacy map[string]any
		if err = yaml.Unmarshal([]byte(part), &legacy); err != nil {
			t.Fatal(err)
		}
		if legacy["kind"] != "Role" {
			continue
		}
		if !allowed(legacy) {
			t.Fatal("unchanged legacy Doubao role must remain admitted")
		}
		broader := clone(legacy)
		rule := broader["rules"].([]any)[0].(map[string]any)
		rule["resourceNames"] = append(rule["resourceNames"].([]any), "ssa-state-agent-runtime-exact-eighti-runtime")
		if allowed(broader) {
			t.Fatal("legacy Doubao role must not gain 8i state access")
		}
	}
	role := objects[1]
	for _, mutation := range []string{"secret", "wildcard", "externalName", "extraVerb"} {
		bad := clone(role)
		rules := bad["rules"].([]any)
		rule := rules[1].(map[string]any)
		switch mutation {
		case "secret":
			rule["resources"] = []any{"secrets"}
		case "wildcard":
			rule["verbs"] = []any{"*"}
		case "externalName":
			rules[4].(map[string]any)["resourceNames"] = []any{"tenant-api"}
		case "extraVerb":
			rule["verbs"] = []any{"create", "list"}
		}
		if allowed(bad) {
			t.Fatal("broader role allowed:", mutation)
		}
	}
	binding := clone(objects[2])
	binding["subjects"].([]any)[0].(map[string]any)["name"] = "unreviewed"
	if allowed(binding) {
		t.Fatal("unreviewed actor allowed")
	}
}
