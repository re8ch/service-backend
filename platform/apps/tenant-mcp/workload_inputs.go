package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path"
	"regexp"
	"strings"
	"time"
)

var errInputs = errors.New("invalid or unavailable workload inputs")
var inputVersion = regexp.MustCompile("^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
var inputPath = regexp.MustCompile("^[A-Za-z0-9_][A-Za-z0-9_./-]{0,239}$")
var inputHash = regexp.MustCompile("^[0-9a-f]{64}$")

const inputRoot = "/run/re8ch/inputs"

func parseInputs(tenant string, raw any, build bool) ([]map[string]any, error) {
	rows := slice(raw)
	if len(rows) == 0 || len(rows) > 16 {
		return nil, errInputs
	}
	var result []map[string]any
	total := 0
	refs := regexp.MustCompile("^binding://" + regexp.QuoteMeta(tenant) + "/provider/[a-f0-9]{32}$")
	for _, r := range rows {
		row := object(r)
		kind, ref, v, target := asString(row, "kind"), asString(row, "binding_ref"), asString(row, "version"), asString(row, "target")
		if !refs.MatchString(ref) || !inputVersion.MatchString(v) || !inputPath.MatchString(target) || path.Clean(target) != target {
			return nil, errInputs
		}
		for _, part := range strings.Split(target, "/") {
			if strings.HasPrefix(part, ".") || build && (part == "Dockerfile" || part == "Dockerfile.dockerignore") {
				return nil, errInputs
			}
		}
		for _, other := range result {
			t := asString(other, "target")
			if strings.HasPrefix(t+"/", target+"/") || strings.HasPrefix(target+"/", t+"/") {
				return nil, errInputs
			}
		}
		entry := map[string]any{"kind": kind, "bindingRef": ref, "version": v, "target": target}
		switch kind {
		case "file", "config":
			n, ok := row["size_bytes"].(float64)
			if !ok || n < 1 || n > 1048576 || n != float64(int(n)) || len(row) != 6 || !inputHash.MatchString(asString(row, "sha256")) {
				return nil, errInputs
			}
			total += int(n)
			if total > 1048576 {
				return nil, errInputs
			}
			entry["sizeBytes"], entry["sha256"] = int(n), row["sha256"]
		case "secret":
			if len(row) != 4 || build && !regexp.MustCompile("^[a-z][a-z0-9-]{0,62}$").MatchString(target) {
				return nil, errInputs
			}
		default:
			return nil, errInputs
		}
		result = append(result, entry)
	}
	return result, nil
}

func buildInputs(tenant string, args map[string]any) ([]map[string]any, error) {
	if !githubContextPattern.MatchString(asString(args, "context")) || args["files"] != nil ||
		!regexp.MustCompile("^[0-9a-f]{40}$").MatchString(asString(args, "revision")) ||
		(args["dockerfile"] != nil && args["dockerfile"] != "Dockerfile") || !flag(args, "sign", true) || !flag(args, "scan", true) {
		return nil, errInputs
	}
	inputs, err := parseInputs(tenant, args["external_inputs"], true)
	for _, i := range inputs {
		if i["kind"] == "secret" && len(object(args["build_args"])) > 0 {
			return nil, errInputs
		}
	}
	return inputs, err
}

type inputClient struct {
	http                 *http.Client
	token, auth, storage string
}

func newInputClient() (inputClient, error) {
	b, err := os.ReadFile("/var/run/secrets/workload-inputs/token")
	if err != nil || len(bytes.TrimSpace(b)) == 0 {
		return inputClient{}, errInputs
	}
	return inputClient{&http.Client{Timeout: 10 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}, strings.TrimSpace(string(b)), os.Getenv("WORKLOAD_INPUT_DECISION_URL"), os.Getenv("WORKLOAD_INPUT_STORAGE_URL")}, nil
}

func (c inputClient) read(ctx context.Context, scope map[string]any) ([]byte, error) {
	endpoint := c.storage
	limit, _ := scope["sizeBytes"].(int)
	if scope["kind"] == "secret" {
		endpoint = c.auth
		limit = 4096
	}
	b, err := json.Marshal(scope)
	if err != nil {
		return nil, errInputs
	}
	req, err := http.NewRequestWithContext(ctx, "POST", endpoint, bytes.NewReader(b))
	if err != nil || req.URL.Scheme != "https" || req.URL.Host == "" || req.URL.User != nil {
		return nil, errInputs
	}
	req.Header.Set("Authorization", "Bearer "+c.token)
	req.Header.Set("Content-Type", "application/json")
	res, err := c.http.Do(req)
	if err != nil {
		return nil, errInputs
	}
	defer res.Body.Close()
	if res.StatusCode != 200 {
		return nil, errInputs
	}
	data, err := io.ReadAll(io.LimitReader(res.Body, int64(limit+1)))
	if err != nil || len(data) > limit {
		return nil, errInputs
	}
	if scope["kind"] != "secret" && (len(data) != limit || fmt.Sprintf("%x", sha256.Sum256(data)) != scope["sha256"]) {
		return nil, errInputs
	}
	return data, nil
}

// Bind the full unmodified template and all inputs together before projecting any key.
func (c inputClient) project(ctx context.Context, tenant, ns string, obj map[string]any, raw any) (map[string]any, error) {
	inputs, err := parseInputs(tenant, raw, false)
	if err != nil {
		return nil, err
	}
	name := asString(object(obj["metadata"]), "name")
	if (obj["kind"] != "Deployment" && obj["kind"] != "Job") || !validKubernetesName(name) {
		return nil, errInputs
	}
	template := object(object(obj["spec"])["template"])
	pod := object(template["spec"])
	containers := slice(pod["containers"])
	if len(containers) != 1 || len(slice(pod["initContainers"])) > 0 {
		return nil, errInputs
	}
	container := object(containers[0])
	_, digest, ok := strings.Cut(asString(container, "image"), "@sha256:")
	if !ok || !inputHash.MatchString(digest) {
		return nil, errInputs
	}
	for _, v := range slice(pod["volumes"]) {
		if object(v)["name"] == "workload-inputs" {
			return nil, errInputs
		}
	}
	for _, m := range slice(container["volumeMounts"]) {
		mp := path.Clean(asString(object(m), "mountPath"))
		if mp == "/" || strings.HasPrefix(mp+"/", inputRoot+"/") || strings.HasPrefix(inputRoot+"/", mp+"/") {
			return nil, errInputs
		}
	}
	encoded, err := json.Marshal(map[string]any{"template": template, "inputs": inputs})
	if err != nil {
		return nil, errInputs
	}
	hash := fmt.Sprintf("%x", sha256.Sum256(encoded))
	if c.http == nil {
		return map[string]any{"templateSha256": hash, "mountPath": inputRoot, "workload": ns + "/" + name, "revision": "sha256:" + digest, "inputs": inputs, "authorized": false}, nil
	}
	var sources, files []any
	binary := map[string]any{}
	for index, item := range inputs {
		ref := item["bindingRef"]
		scope := map[string]any{"tenant": tenant, "workload": ns + "/" + name, "phase": "runtime", "operation": "read", "audience": "workload-executor", "revision": "sha256:" + digest, "resourceRef": ref, "templateSha256": hash}
		for k, v := range item {
			if k != "bindingRef" {
				scope[k] = v
			}
		}
		data, err := c.read(ctx, scope)
		if err != nil {
			return nil, err
		}
		if item["kind"] == "secret" {
			var d struct {
				Allowed                           bool
				BindingRef, SecretName, SecretKey string
				ExpiresAt                         time.Time
			}
			if json.Unmarshal(data, &d) != nil || !d.Allowed || d.BindingRef != ref || !time.Now().Before(d.ExpiresAt) || !validKubernetesName(d.SecretName) || len(d.SecretName) > 63 || strings.Contains(d.SecretName, ".") || !inputVersion.MatchString(d.SecretKey) || strings.Contains(d.SecretKey, "..") {
				return nil, errInputs
			}
			sources = append(sources, map[string]any{"secret": map[string]any{"name": d.SecretName, "items": []any{map[string]any{"key": d.SecretKey, "path": item["target"]}}}})
		} else {
			key := fmt.Sprintf("file-%d", index)
			binary[key] = base64.StdEncoding.EncodeToString(data)
			files = append(files, map[string]any{"key": key, "path": item["target"]})
		}
	}
	var cm map[string]any
	if len(files) > 0 {
		cmName := "inputs-" + hash[:40]
		cm = map[string]any{"apiVersion": "v1", "kind": "ConfigMap", "immutable": true, "metadata": map[string]any{"name": cmName, "namespace": ns}, "binaryData": binary}
		sources = append(sources, map[string]any{"configMap": map[string]any{"name": cmName, "items": files}})
	}
	pod["volumes"] = append(slice(pod["volumes"]), map[string]any{"name": "workload-inputs", "projected": map[string]any{"defaultMode": 0440, "sources": sources}})
	container["volumeMounts"] = append(slice(container["volumeMounts"]), map[string]any{"name": "workload-inputs", "mountPath": inputRoot, "readOnly": true})
	return cm, nil
}
