package main

import (
	"bytes"
	"encoding/json"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestConformanceTargetHashMatchesPythonWithoutNumberRounding(t *testing.T) {
	spec := map[string]any{"checks": map[string]any{"rationale": "中文 <>& \u2028 😀"}, "limits": map[string]any{"exact": int64(9007199254740993)}, "enabled": false}
	if !conformanceSpecNumbers(spec) {
		t.Fatal("valid integer spec rejected")
	}
	raw, err := canonicalJSON(spec)
	if err != nil {
		t.Fatal(err)
	}
	expected, _ := canonicalHash(spec)
	root, _ := filepath.Abs(filepath.Join("..", "..", "..", "operations", "cloud-platform"))
	python := os.Getenv("CONFORMANCE_READ_TEST_PYTHON")
	if python == "" {
		python = "python3"
	}
	cmd := exec.Command(python, "-c", "import json,sys;sys.path.insert(0,sys.argv[1]);from conformance_read_runtime import hash_spec;print(hash_spec(json.load(sys.stdin)))", root)
	cmd.Stdin = bytes.NewReader(raw)
	out, err := cmd.Output()
	if err != nil || strings.TrimSpace(string(out)) != expected {
		t.Fatal("Go/Python target identity differs", err, string(out), expected)
	}
	for _, value := range []any{float64(1), json.Number("1.0"), json.Number("1e3"), json.Number("9223372036854775808")} {
		if conformanceSpecNumbers(map[string]any{"number": value}) {
			t.Fatal("noncanonical target number accepted", value)
		}
	}
}

func TestConformanceHTTPBodyCannotHideTrailingResultBeyondLimit(t *testing.T) {
	body := `{"idempotencyKey":"fixed-request-key"}` + strings.Repeat(" ", 4096) + `{"result":"Succeeded"}`
	request := httptest.NewRequest("POST", "/platform/conformance/read-requests", strings.NewReader(body))
	var input conformanceReadInput
	if decodeConformanceHTTP(request, &input) == nil {
		t.Fatal("oversized trailing result was ignored")
	}
}
