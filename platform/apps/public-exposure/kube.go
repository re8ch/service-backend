package main

import (
	"bytes"
	"context"
	"crypto/tls"
	"crypto/x509"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

const (
	serviceAccountDir = "/var/run/secrets/kubernetes.io/serviceaccount"
	routeAPI          = "/apis/gateway.networking.k8s.io/v1"
	tenancyAPI        = "/apis/tenancy.re8ch.com/v1alpha1"
	fieldManager      = "re8ch-public-exposure"
	maxListBytes      = 32 << 20
)

var (
	errNotFound = errors.New("not found")
	errConflict = errors.New("the address changed during this request; preview it again")
)

type kubeClient struct {
	base      string
	tokenFile string
	client    *http.Client
}

func inClusterKube() (*kubeClient, error) {
	host, port := os.Getenv("KUBERNETES_SERVICE_HOST"), os.Getenv("KUBERNETES_SERVICE_PORT")
	ca, err := os.ReadFile(serviceAccountDir + "/ca.crt")
	pool := x509.NewCertPool()
	if host == "" || port == "" || err != nil || !pool.AppendCertsFromPEM(ca) {
		return nil, errors.New("in-cluster Kubernetes configuration is required")
	}
	if strings.Contains(host, ":") {
		host = "[" + host + "]"
	}
	return &kubeClient{base: "https://" + host + ":" + port, tokenFile: serviceAccountDir + "/token", client: &http.Client{
		Timeout:   15 * time.Second,
		Transport: &http.Transport{TLSClientConfig: &tls.Config{RootCAs: pool, MinVersion: tls.VersionTLS12}},
	}}, nil
}

func (k *kubeClient) do(ctx context.Context, method, path string, body any) (map[string]any, error) {
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			return nil, err
		}
		reader = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, k.base+path, reader)
	if err != nil {
		return nil, err
	}
	if k.tokenFile != "" {
		// The kubelet rotates this file, so it is read for each request.
		token, err := os.ReadFile(k.tokenFile)
		if err != nil {
			return nil, errors.New("Kubernetes identity is unavailable")
		}
		req.Header.Set("Authorization", "Bearer "+strings.TrimSpace(string(token)))
	}
	req.Header.Set("Accept", "application/json")
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := k.client.Do(req)
	if err != nil {
		return nil, errors.New("Kubernetes API is unavailable")
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxListBytes+1))
	if err != nil || len(raw) > maxListBytes {
		return nil, errors.New("Kubernetes API response is unusable")
	}
	switch {
	case resp.StatusCode == http.StatusNotFound:
		return nil, errNotFound
	case resp.StatusCode == http.StatusConflict:
		return nil, errConflict
	case resp.StatusCode/100 != 2:
		return nil, fmt.Errorf("Kubernetes API refused the request with HTTP %d", resp.StatusCode)
	}
	var value map[string]any
	if json.Unmarshal(raw, &value) != nil {
		return nil, errors.New("Kubernetes API response is unusable")
	}
	return value, nil
}

func (k *kubeClient) list(ctx context.Context, path string) ([]map[string]any, error) {
	value, err := k.do(ctx, http.MethodGet, path, nil)
	if err != nil {
		return nil, err
	}
	raw, ok := value["items"].([]any)
	if !ok {
		return nil, errors.New("Kubernetes API response is unusable")
	}
	items := make([]map[string]any, 0, len(raw))
	for _, item := range raw {
		items = append(items, object(item))
	}
	return items, nil
}

func routePath(namespace, name string) string {
	path := routeAPI + "/namespaces/" + url.PathEscape(namespace) + "/httproutes"
	if name != "" {
		path += "/" + url.PathEscape(name)
	}
	return path
}

func object(v any) map[string]any { m, _ := v.(map[string]any); return m }
func slice(v any) []any           { s, _ := v.([]any); return s }
func text(m map[string]any, keys ...string) string {
	for _, key := range keys[:len(keys)-1] {
		m = object(m[key])
	}
	s, _ := m[keys[len(keys)-1]].(string)
	return s
}
func number(v any) int {
	switch n := v.(type) {
	case float64:
		return int(n)
	case int:
		return n
	}
	return 0
}
