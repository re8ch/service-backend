package main

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
	"time"
)

func fixtureInputs() []any {
	ref := "binding://acme/provider/"
	return []any{
		map[string]any{"kind": "config", "binding_ref": ref + strings.Repeat("a", 32), "target": "config/settings", "version": "v1", "sha256": sha256Hex("settings"), "size_bytes": float64(8)},
		map[string]any{"kind": "secret", "binding_ref": ref + strings.Repeat("b", 32), "target": "npm", "version": "v2"},
	}
}
func TestExternalInputPolicy(t *testing.T) {
	for _, change := range []map[string]any{{"target": "../config"}, {"target": "npm/nested"}, {"target": "a//b"}, {"target": "/root"}, {"sha256": "bad"}, {"size_bytes": 1.5}, {"size_bytes": 1048577.0}, {"secret": "raw"}, {"binding_ref": "binding://other/provider/" + strings.Repeat("b", 32)}} {
		rows := fixtureInputs()
		for k, v := range change {
			object(rows[0])[k] = v
		}
		if _, err := parseInputs("acme", rows, true); err == nil {
			t.Fatal(change)
		}
	}
}
func TestExternalBuild(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var b map[string]any
		json.NewDecoder(r.Body).Decode(&b)
		if r.URL.Path != "/v1/builds/with-inputs" || b["context"] != "https://github.com/acme/app.git" || b["files"] != nil || len(slice(b["externalInputs"])) != 2 {
			t.Error("missing context or input")
		}
		json.NewEncoder(w).Encode(map[string]any{"state": "Pending"})
	}))
	defer srv.Close()
	t.Setenv("HARBOR_SUPPLY_CHAIN_URL", srv.URL)
	t.Setenv("HARBOR_SUPPLY_CHAIN_TOKEN", "fixture")
	args := map[string]any{"context": "https://github.com/acme/app.git", "repository": "app", "tag": "v1", "revision": strings.Repeat("a", 40), "external_inputs": fixtureInputs()}
	if _, err := startBuild(context.Background(), "acme", "acme", args); err != nil {
		t.Fatal(err)
	}
	for k, v := range map[string]any{"files": map[string]any{}, "revision": "main", "build_args": map[string]any{"token": "bad"}, "scan": false} {
		old := args[k]
		args[k] = v
		if _, err := buildInputs("acme", args); err == nil {
			t.Fatal(k)
		}
		args[k] = old
	}
}
func TestRuntimeInputs(t *testing.T) {
	for _, mode := range []string{"ok", "revoked", "expired", "foreign", "corrupt", "oversize"} {
		t.Run(mode, func(t *testing.T) {
			srv := httptest.NewTLSServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
				var b map[string]any
				json.NewDecoder(r.Body).Decode(&b)
				if r.Header.Get("Authorization") != "Bearer fixture" || b["workload"] != "acme/app" || b["audience"] != "workload-executor" || b["phase"] != "runtime" || !inputHash.MatchString(asString(b, "templateSha256")) {
					t.Error("bad scope")
				}
				if r.URL.Path == "/read" {
					data := "settings"
					if mode == "corrupt" {
						data = "settinGs"
					}
					if mode == "oversize" {
						data += "1"
					}
					w.Write([]byte(data))
					return
				}
				if mode == "revoked" {
					w.WriteHeader(403)
					return
				}
				exp := time.Now().Add(time.Minute)
				if mode == "expired" {
					exp = time.Now().Add(-time.Minute)
				}
				ref := b["resourceRef"]
				if mode == "foreign" {
					ref = "foreign"
				}
				json.NewEncoder(w).Encode(map[string]any{"allowed": true, "bindingRef": ref, "expiresAt": exp, "secretName": "approved-v2", "secretKey": "token"})
			}))
			defer srv.Close()
			c := inputClient{srv.Client(), "fixture", srv.URL + "/decision", srv.URL + "/read"}
			container := map[string]any{"name": "app", "image": "acme/app@sha256:" + strings.Repeat("a", 64)}
			pod := map[string]any{"containers": []any{container}}
			obj := map[string]any{"kind": "Deployment", "metadata": map[string]any{"name": "app"}, "spec": map[string]any{"template": map[string]any{"spec": pod}}}
			cm, err := c.project(context.Background(), "acme", "acme", obj, fixtureInputs())
			if mode != "ok" {
				if err == nil || cm != nil || pod["volumes"] != nil {
					t.Fatal("partial or unauthorized mount")
				}
				return
			}
			if err != nil || cm["immutable"] != true || object(cm["binaryData"])["file-0"] != "c2V0dGluZ3M=" {
				t.Fatal(err, cm)
			}
			mount := object(slice(container["volumeMounts"])[0])
			if mount["readOnly"] != true || mount["mountPath"] != inputRoot {
				t.Fatal(mount)
			}
			vol := object(slice(pod["volumes"])[0])
			if err := validateTenantVolume(vol); err != nil {
				t.Fatal(err)
			}
			raw, _ := json.Marshal(obj)
			if !strings.Contains(string(raw), "approved-v2") || strings.Contains(string(raw), "fixture") {
				t.Fatal("projection")
			}
		})
	}
}
