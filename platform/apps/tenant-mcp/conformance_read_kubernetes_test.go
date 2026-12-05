package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Opt-in only: one isolated local API is used, never a production kubeconfig.
func conformanceLocalKube(t *testing.T, fault string) (func([]string, any) ([]byte, error), map[string]any, bool) {
	t.Helper()
	cfg := os.Getenv("CONFORMANCE_READ_TEST_KUBECONFIG")
	if cfg == "" {
		t.Skip("requires isolated loopback Kubernetes API")
	}
	run := func(argv []string, in any) ([]byte, error) {
		ctx, cancel := context.WithTimeout(context.Background(), 40*time.Second)
		defer cancel()
		cmd := exec.CommandContext(ctx, "kubectl", append([]string{"--kubeconfig", cfg}, argv...)...)
		if in != nil {
			raw, _ := json.Marshal(in)
			cmd.Stdin = bytes.NewReader(raw)
		}
		out, err := cmd.Output()
		if failure, ok := err.(*exec.ExitError); ok {
			out = append(out, failure.Stderr...)
		}
		return out, err
	}
	raw, err := run([]string{"config", "view", "--minify", "-o", "json"}, nil)
	if err != nil {
		t.Fatal("local Kubernetes context unavailable")
	}
	var c map[string]any
	json.Unmarshal(raw, &c)
	clusters, _ := c["clusters"].([]any)
	if asString(c, "current-context") != "kind-codex-4140-handoff" || len(clusters) != 1 || !strings.HasPrefix(asString(object(object(clusters[0])["cluster"]), "server"), "https://127.0.0.1:") {
		t.Fatal("refusing non-loopback Kubernetes context")
	}
	raw, err = run([]string{"get", "deployment", "api-conformance-controller", "-n", "api-conformance-system", "--ignore-not-found", "-o", "json"}, nil)
	if err != nil {
		t.Fatal("cannot establish isolated local controller absence")
	}
	if len(bytes.TrimSpace(raw)) != 0 {
		t.Skip("local live controller would consume this isolated API fixture")
	}
	must := func(argv []string, in any) []byte {
		t.Helper()
		out, err := run(argv, in)
		if err != nil {
			t.Fatalf("local fixture command %v failed: %s", argv, out)
		}
		return out
	}
	crdFile := filepath.Join("..", "..", "..", "operations", "api-conformance", "crds.yaml")
	var docs []map[string]any
	decoder := json.NewDecoder(bytes.NewReader(must([]string{"create", "--dry-run=client", "-f", crdFile, "-o", "json"}, nil)))
	for {
		var d map[string]any
		err := decoder.Decode(&d)
		if err == io.EOF {
			break
		}
		if err != nil {
			t.Fatal("invalid local CRD rendering", err)
		}
		docs = append(docs, d)
	}
	if len(docs) != 2 {
		t.Fatal("expected exactly two local fixture CRDs")
	}
	ownsRunCRD := false
	for _, d := range docs {
		name := asString(object(d["metadata"]), "name")
		if name != "apiconformanceruns.conformance.re8ch.com" && name != "apiconformancetargets.conformance.re8ch.com" {
			t.Fatal("unexpected fixture CRD")
		}
		existing := must([]string{"get", "crd", name, "--ignore-not-found", "-o", "json"}, nil)
		if len(bytes.TrimSpace(existing)) == 0 {
			if name == "apiconformanceruns.conformance.re8ch.com" {
				ownsRunCRD = true
			}
			must([]string{"create", "-f", "-"}, d)
			must([]string{"wait", "--for=condition=Established", "crd", name, "--timeout=20s"}, nil)
			t.Cleanup(func() {
				run([]string{"delete", "crd", name, "--ignore-not-found", "--wait=true", "--timeout=30s"}, nil)
			})
		}
	}
	ns := must([]string{"get", "namespace", "api-conformance-system", "--ignore-not-found", "-o", "json"}, nil)
	if len(bytes.TrimSpace(ns)) == 0 {
		must([]string{"create", "namespace", "api-conformance-system"}, nil)
		t.Cleanup(func() {
			run([]string{"delete", "namespace", "api-conformance-system", "--ignore-not-found", "--wait=true", "--timeout=30s"}, nil)
		})
	}
	existing := must([]string{"get", "apiconformancetargets.conformance.re8ch.com", conformanceReadTarget, "-n", "api-conformance-system", "--ignore-not-found", "-o", "json"}, nil)
	if len(bytes.TrimSpace(existing)) != 0 {
		t.Fatal("refusing to replace an existing local target")
	}
	target := conformanceTargetFixture()
	m := object(target["metadata"])
	delete(m, "uid")
	delete(m, "resourceVersion")
	delete(m, "generation")
	var created map[string]any
	createdDecoder := json.NewDecoder(bytes.NewReader(must([]string{"create", "-f", "-", "-o", "json"}, target)))
	createdDecoder.UseNumber()
	if err := createdDecoder.Decode(&created); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		run([]string{"delete", "apiconformancetargets.conformance.re8ch.com", conformanceReadTarget, "-n", "api-conformance-system", "--ignore-not-found"}, nil)
	})
	setupConformanceControllerFixture(t, run, must, fault)

	return run, created, ownsRunCRD
}

func setupConformanceControllerFixture(t *testing.T, run func([]string, any) ([]byte, error), must func([]string, any) []byte, fault string) {
	t.Helper()
	ns := "api-conformance-system"
	// This actual Python controller Pod has no API RBAC. It can demonstrate its
	// mounted code/feature identity without scheduling Jobs or external traffic.
	must([]string{"create", "serviceaccount", "conformance-read-fixture", "-n", ns}, nil)
	t.Cleanup(func() {
		run([]string{"delete", "serviceaccount", "conformance-read-fixture", "-n", ns, "--ignore-not-found"}, nil)
	})
	for _, permission := range [][]string{{"list", "apiconformancetargets.conformance.re8ch.com"}, {"create", "jobs"}} {
		out, _ := run(append([]string{"auth", "can-i"}, append(permission, "--as=system:serviceaccount:"+ns+":conformance-read-fixture", "-n", ns)...), nil)
		if strings.TrimSpace(string(out)) != "no" {
			t.Fatal("fixture controller must have no execution authority")
		}
	}
	data := map[string]any{}
	controllerHash := ""
	for _, name := range []string{"controller.py", "contract.py", "delivery.py"} {
		raw, err := os.ReadFile(filepath.Join("..", "..", "..", "operations", "api-conformance", name))
		if err != nil {
			t.Fatal(err)
		}
		if name == "controller.py" {
			controllerHash = fmt.Sprintf("%x", sha256.Sum256(raw))
			if fault == "old-controller" {
				data["controller-"+controllerHash+".py"] = "import time\ntime.sleep(3600)\n"
			} else {
				data["controller-"+controllerHash+".py"] = string(raw)
			}
		} else {
			data[name] = string(raw)
		}
	}
	cm := map[string]any{"apiVersion": "v1", "kind": "ConfigMap", "metadata": map[string]any{"name": "conformance-read-fixture-code", "namespace": ns}, "data": data}
	must([]string{"create", "-f", "-"}, cm)
	t.Cleanup(func() {
		run([]string{"delete", "configmap", "conformance-read-fixture-code", "-n", ns, "--ignore-not-found"}, nil)
	})
	labels := map[string]any{"app.kubernetes.io/name": "api-conformance-controller"}
	deployment := map[string]any{"apiVersion": "apps/v1", "kind": "Deployment", "metadata": map[string]any{"name": "api-conformance-controller", "namespace": ns}, "spec": map[string]any{"replicas": 1, "selector": map[string]any{"matchLabels": labels}, "template": map[string]any{"metadata": map[string]any{"labels": labels}, "spec": map[string]any{"serviceAccountName": "conformance-read-fixture", "terminationGracePeriodSeconds": 1,
		"containers": []any{map[string]any{"name": "controller", "image": "python:3.13-alpine@sha256:540c7d91f98ff6880174c40e99067bf5941eb54d818a7a5e094d188b196a934d", "command": []string{"python", "/app/controller.py"}, "env": []any{map[string]any{"name": "DISCOVERY_ENABLED", "value": "false"}, map[string]any{"name": "PYTHONDONTWRITEBYTECODE", "value": "1"}}, "volumeMounts": []any{map[string]any{"name": "code", "mountPath": "/app", "readOnly": true}}}},
		"volumes":    []any{map[string]any{"name": "code", "configMap": map[string]any{"name": "conformance-read-fixture-code", "optional": false, "items": []any{map[string]any{"key": "controller-" + controllerHash + ".py", "path": "controller.py"}, map[string]any{"key": "contract.py", "path": "contract.py"}, map[string]any{"key": "delivery.py", "path": "delivery.py"}}}}}}}}}
	must([]string{"create", "-f", "-"}, deployment)
	t.Cleanup(func() {
		run([]string{"delete", "deployment", "api-conformance-controller", "-n", ns, "--ignore-not-found", "--wait=true"}, nil)
	})
	must([]string{"rollout", "status", "deployment/api-conformance-controller", "-n", ns, "--timeout=35s"}, nil)
}

func TestConformanceRealPostgresHTTPKubernetesLifecycle(t *testing.T) {
	for _, fault := range []string{"none", "lost-after-create", "absent-unknown", "schema-pruned", "old-controller"} {
		t.Run(fault, func(t *testing.T) {
			kube, target, ownsRunCRD := conformanceLocalKube(t, fault)
			if fault == "schema-pruned" {
				if !ownsRunCRD {
					t.Skip("will not alter a shared local CRD")
				}
				if _, err := kube([]string{"patch", "crd", "apiconformanceruns.conformance.re8ch.com", "--type=json", "-p", `[{"op":"remove","path":"/spec/versions/0/schema/openAPIV3Schema/properties/spec/properties/operationBinding"}]`}, nil); err != nil {
					t.Fatal(err)
				}
			}
			f := conformanceHTTP(t)
			f.input = conformanceReadInput{IdempotencyKey: "local-kube-fixed-key"}
			cfg := os.Getenv("CONFORMANCE_READ_TEST_KUBECONFIG")
			python := os.Getenv("CONFORMANCE_READ_TEST_PYTHON")
			if python == "" {
				python = "python3"
			}
			helper := filepath.Join("..", "..", "..", "tests", "conformance_read_fixture_server.py")
			runtimeFault := fault
			if fault == "schema-pruned" || fault == "old-controller" {
				runtimeFault = "none"
			}
			cmd := exec.Command(python, helper, "--kubeconfig", cfg, "--authority", f.main.URL, "--fault", runtimeFault)
			var stderr bytes.Buffer
			cmd.Stderr = &stderr
			stdout, err := cmd.StdoutPipe()
			if err != nil {
				t.Fatal(err)
			}
			if err = cmd.Start(); err != nil {
				t.Fatal(err)
			}
			t.Cleanup(func() { cmd.Process.Kill(); cmd.Wait() })
			line := make(chan string, 1)
			go func() { s, _ := bufio.NewReader(stdout).ReadString('\n'); line <- s }()
			var address map[string]string
			select {
			case text := <-line:
				if json.Unmarshal([]byte(text), &address) != nil {
					t.Fatal("local runtime harness failed to start")
				}
			case <-time.After(15 * time.Second):
				t.Fatal("local runtime harness startup timed out")
			}
			origin, _ := url.Parse(address["url"])
			if origin.Scheme != "http" || origin.Hostname() != "127.0.0.1" {
				t.Fatal("unsafe fixture origin")
			}
			conformanceReadClient = &http.Client{Transport: conformanceRewrite{origin}}
			status, out := f.call(t, "/platform/conformance/read-requests", f.token, f.input)
			if fault == "old-controller" {
				if status != 503 || journalCount(t, f.journal.db, "operations", "admin") != 0 {
					t.Fatal("unsupported controller admitted a request", status, out)
				}
				return
			}
			if status != 200 {
				t.Fatal(status, out)
			}
			receipt := object(out["operation"])
			op := asString(receipt, "operationId")
			name, _ := conformanceRunName(op)
			t.Cleanup(func() {
				kube([]string{"delete", "apiconformanceruns.conformance.re8ch.com", name, "-n", "api-conformance-system", "--ignore-not-found"}, nil)
			})
			expected := "Succeeded"
			if fault == "absent-unknown" || fault == "schema-pruned" {
				expected = "ReconciliationRequired"
			}
			if receipt["state"] != expected || out["businessVerified"] != false {
				t.Fatal("incorrect acceptance result", out)
			}
			beforeRV := asString(object(target["metadata"]), "resourceVersion")
			if _, err = kube([]string{"patch", "apiconformancetargets.conformance.re8ch.com", conformanceReadTarget, "-n", "api-conformance-system", "--subresource=status", "--type=merge", "-p", `{"status":{"consecutivePasses":0}}`}, nil); err != nil {
				t.Fatal(err)
			}
			rawTarget, err := kube([]string{"get", "apiconformancetargets.conformance.re8ch.com", conformanceReadTarget, "-n", "api-conformance-system", "-o", "json"}, nil)
			if err != nil {
				t.Fatal(err)
			}
			var statusTarget map[string]any
			statusDecoder := json.NewDecoder(bytes.NewReader(rawTarget))
			statusDecoder.UseNumber()
			if err := statusDecoder.Decode(&statusTarget); err != nil {
				t.Fatal(err)
			}
			a, _ := canonicalHash(target["spec"])
			b, _ := canonicalHash(statusTarget["spec"])
			if a != b || object(target["metadata"])["generation"] != object(statusTarget["metadata"])["generation"] || beforeRV == asString(object(statusTarget["metadata"]), "resourceVersion") {
				t.Fatal("status-only precondition fixture changed material spec")
			}
			status, again := f.call(t, "/platform/conformance/read-requests", f.token, f.input)
			if status != 200 || object(again["operation"])["operationId"] != op || object(again["operation"])["state"] != expected {
				t.Fatal("replay changed immutable identity", status, again)
			}
			resp, err := http.Get(address["url"] + "/fixture-counts")
			if err != nil {
				t.Fatal(err)
			}
			var counts map[string]int
			json.NewDecoder(resp.Body).Decode(&counts)
			resp.Body.Close()
			creates := 1
			if fault == "absent-unknown" || fault == "schema-pruned" {
				creates = 0
			}
			if counts["creates"] != creates || counts["effects"] != 1 {
				t.Fatal("uncertain request resent creation", counts)
			}
			if fault != "absent-unknown" && fault != "schema-pruned" {
				raw, err := kube([]string{"get", "apiconformanceruns.conformance.re8ch.com", name, "-n", "api-conformance-system", "-o", "json"}, nil)
				if err != nil {
					t.Fatal(err)
				}
				var run map[string]any
				json.Unmarshal(raw, &run)
				c, _, err := conformanceCommandFromTarget(target)
				if err != nil {
					t.Fatal(err)
				}
				if _, err = confirmConformanceRun(c, op, asString(receipt, "requestHash"), run); err != nil {
					t.Fatal(err)
				}
				_, err = kube([]string{"patch", "apiconformanceruns.conformance.re8ch.com", name, "-n", "api-conformance-system", "--type=merge", "-p", `{"spec":{"mode":"mutation"}}`}, nil)
				if err == nil {
					t.Fatal("Run spec was mutable")
				}
				_, err = kube([]string{"patch", "apiconformanceruns.conformance.re8ch.com", name, "-n", "api-conformance-system", "--type=merge", "-p", `{"spec":{"operationBinding":{"targetUID":"99999999-9999-4999-8999-999999999999"}}}`}, nil)
				if err == nil {
					t.Fatal("Run operation binding was mutable")
				}

			}
		})
	}
}
func strconvGeneration(v any) (int64, error) {
	var number json.Number
	raw, _ := json.Marshal(v)
	if err := json.Unmarshal(raw, &number); err != nil {
		return 0, err
	}
	return number.Int64()
}
