package main

import (
	"context"
	"strings"
	"time"
)

func ownedBy(meta map[string]any, kind string, uids map[string]bool) bool {
	for _, v := range slice(meta["ownerReferences"]) {
		o := object(v)
		if o["controller"] == true && o["kind"] == kind && asString(o, "uid") != "" && uids[asString(o, "uid")] {
			return true
		}
	}
	return false
}

// Labels reduce list size. Only the Deployment -> ReplicaSet -> Pod UID chain establishes attribution.
func workloadDiagnostics(parent context.Context, ns, name, ref string) (any, error) {
	ctx, cancel := context.WithTimeout(parent, 8*time.Second)
	defer cancel()
	cmd := func(args ...string) []string { return append([]string{"kubectl", "--namespace", ns}, args...) }
	get := func(args ...string) (map[string]any, error) {
		return commandJSON(ctx, cmd(append(append([]string{"get"}, args...), "-o", "json")...))
	}
	dep, e := get("deployment", name)
	meta := object(dep["metadata"])
	if e != nil || meta["namespace"] != ns || meta["name"] != name || object(meta["annotations"])["catalog.re8ch.com/service"] != ref || asString(meta, "uid") == "" {
		return nil, errExecutorScope
	}
	selector := "app.kubernetes.io/name=" + name
	rs, e := get("replicasets", "-l", selector)
	if e != nil {
		return nil, errExecutorScope
	}
	controllers := map[string]bool{}
	for _, row := range slice(rs["items"]) {
		m := object(object(row)["metadata"])
		if m["namespace"] == ns && ownedBy(m, "Deployment", map[string]bool{asString(meta, "uid"): true}) {
			controllers[asString(m, "uid")] = true
		}
	}
	pods, e := get("pods", "-l", selector)
	if e != nil {
		return nil, errExecutorScope
	}
	results := []any{}
	out := map[string]any{"serviceRef": ref, "namespace": ns}
	for _, row := range slice(pods["items"]) {
		pod := object(row)
		m := object(pod["metadata"])
		p := asString(m, "name")
		uid := asString(m, "uid")
		if m["namespace"] != ns || uid == "" || !validKubernetesName(p) || !ownedBy(m, "ReplicaSet", controllers) {
			continue
		}
		if len(results) >= 3 {
			out["truncated"] = true
			break
		}
		item := map[string]any{"pod": p, "phase": object(pod["status"])["phase"], "events": nil, "usage": nil, "logSummary": nil}
		results = append(results, item)
		for _, raw := range slice(object(pod["status"])["containerStatuses"]) {
			c := object(raw)
			if c["name"] == "http" {
				item["restarts"] = c["restartCount"]
				item["waitingReason"] = object(object(c["state"])["waiting"])["reason"]
			}
		}
		if ev, err := get("events", "--field-selector", "involvedObject.uid="+uid); err == nil {
			reasons := map[string]int{}
			for _, v := range slice(ev["items"]) {
				event := object(v)
				if object(event["involvedObject"])["uid"] == uid {
					reasons[asString(event, "reason")]++
				}
			}
			item["events"] = reasons
		}
		if metrics, err := get("pods.metrics.k8s.io", p); err == nil {
			for _, v := range slice(metrics["containers"]) {
				c := object(v)
				if c["name"] == "http" {
					usage := object(c["usage"])
					item["usage"] = map[string]any{"cpu": usage["cpu"], "memory": usage["memory"], "timestamp": metrics["timestamp"]}
				}
			}
		}
		logs := commandResult(ctx, cmd("logs", p, "-c", "http", "--tail=100", "--limit-bytes=32768"), nil, 2)
		if logs["exit_code"] == 0 {
			item["logSummary"] = logCounts(asString(logs, "stdout"))
		}
	}
	out["pods"] = results
	return out, nil
}

func logCounts(body string) map[string]int {
	counts := map[string]int{"lines": 0, "errorLines": 0}
	for _, line := range strings.Split(body, "\n") {
		if line != "" {
			counts["lines"]++
			if strings.Contains(strings.ToLower(line), "error") {
				counts["errorLines"]++
			}
		}
	}
	return counts
}
