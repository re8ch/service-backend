package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"
)

var agentProductTransport http.RoundTripper = http.DefaultTransport

// This host is an ordinary consumer. Only the original verified caller bearer
// crosses the boundary; 8i resolves its own subject and active organization.
// Missing configuration fails closed rather than reviving Identity RPC writes.
func agentProductCall(ctx context.Context, id identity, method, path string, body any) (json.RawMessage, error) {
	base, e := url.Parse(os.Getenv("EIGHTI_API_URL"))
	if e != nil || base.Host == "" || base.Scheme != "https" || base.User != nil || base.RawQuery != "" || base.Fragment != "" {
		return nil, errors.New("8i API HTTPS endpoint required")
	}
	if id.Token == "" || id.Service {
		return nil, errors.New("8i caller identity required")
	}
	base.Path = strings.TrimSuffix(base.Path, "/") + path
	var encoded []byte
	if body != nil {
		encoded, e = json.Marshal(body)
		if e != nil {
			return nil, e
		}
	}
	req, e := http.NewRequestWithContext(ctx, method, base.String(), bytes.NewReader(encoded))
	if e != nil {
		return nil, e
	}
	req.Header.Set("Authorization", "Bearer "+id.Token)
	req.Header.Set("Content-Type", "application/json")
	client := &http.Client{Transport: agentProductTransport, Timeout: 3 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	response, e := client.Do(req)
	if e != nil {
		return nil, errors.New("8i API unavailable")
	}
	defer response.Body.Close()
	if response.StatusCode != 200 {
		return nil, errors.New("8i API rejected operation")
	}
	raw, e := io.ReadAll(io.LimitReader(response.Body, (1<<20)+1))
	if e != nil || len(raw) > 1<<20 {
		return nil, errors.New("invalid 8i response")
	}
	var envelope struct {
		Result json.RawMessage `json:"result"`
		Error  json.RawMessage `json:"error"`
	}
	if json.Unmarshal(raw, &envelope) != nil || len(envelope.Result) == 0 || string(envelope.Result) == "null" || (len(envelope.Error) > 0 && string(envelope.Error) != "null") {
		return nil, errors.New("invalid 8i response")
	}
	return envelope.Result, nil
}
