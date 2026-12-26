package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"regexp"
	"strings"
	"time"
)

const githubDiscussionMetadataQuery = `query GovernanceDiscussionMetadata($owner:String!,$repo:String!,$number:Int!){repository(owner:$owner,name:$repo){nameWithOwner isPrivate discussion(number:$number){id number title url createdAt updatedAt comments{totalCount}}}}`

var githubSourceOwner = regexp.MustCompile(`^[A-Za-z0-9][A-Za-z0-9-]{0,38}$`)

func githubGovernanceMetadataRead(in githubGovernanceInput) bool {
	return in.Operation == "get" && (in.Resource == "issue" || in.Resource == "pull_request" || in.Resource == "discussion")
}

// Only server-authenticated, fixed-shape metadata reads use this path. GraphQL's
// POST transport is not a mutation and never accepts a caller-supplied query.
func githubGovernanceSourceMetadata(ctx context.Context, id identity, in githubGovernanceInput) (any, error) {
	if !githubGovernanceMetadataRead(in) || (in.Capability != "" && in.Capability != "governance") ||
		!githubSourceOwner.MatchString(in.Owner) || !githubGovernanceName.MatchString(in.Repo) || in.Repo == "." || in.Repo == ".." ||
		in.ID <= 0 || in.ID > 2147483647 || in.Name != "" || len(in.Body) != 0 || in.Apply || in.PlanHash != "" {
		return nil, errors.New("metadata reads require governance, an exact repository and number, and no body or mutation options")
	}
	owner, repo := strings.ToLower(in.Owner), in.Repo
	token, expires, err := githubGovernanceToken(ctx, "governance", owner)
	if err != nil {
		return nil, err
	}
	client := &http.Client{Timeout: 30 * time.Second, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	read := func(method, path string, body any, target any) error {
		var payload []byte
		if body != nil {
			var err error
			payload, err = json.Marshal(body)
			if err != nil {
				return errors.New("invalid fixed metadata request")
			}
		}
		req, err := http.NewRequestWithContext(ctx, method, "https://api.github.com"+path, bytes.NewReader(payload))
		if err != nil {
			return errors.New("invalid fixed metadata endpoint")
		}
		req.Header.Set("Authorization", "Bearer "+token)
		req.Header.Set("Accept", "application/vnd.github+json")
		req.Header.Set("X-GitHub-Api-Version", "2022-11-28")
		if body != nil {
			req.Header.Set("Content-Type", "application/json")
		}
		response, err := client.Do(req)
		if err != nil {
			return errors.New("GitHub metadata transport unavailable")
		}
		defer response.Body.Close()
		if response.StatusCode/100 != 2 {
			return fmt.Errorf("GitHub metadata read returned HTTP %d", response.StatusCode)
		}
		raw, err := io.ReadAll(io.LimitReader(response.Body, (2<<20)+1))
		if err != nil || len(raw) > 2<<20 {
			return errors.New("GitHub metadata response exceeds its read boundary")
		}
		if json.Unmarshal(raw, target) != nil {
			return errors.New("invalid GitHub metadata response")
		}
		return nil
	}
	var repositoryName string
	var private *bool
	var item map[string]any
	path := fmt.Sprintf("/repos/%s/%s", owner, repo)
	if in.Resource == "discussion" {
		var result struct {
			Errors []json.RawMessage `json:"errors"`
			Data   struct {
				Repository *struct {
					Name       string `json:"nameWithOwner"`
					Private    *bool  `json:"isPrivate"`
					Discussion *struct {
						ID       string `json:"id"`
						Number   int64  `json:"number"`
						Title    string `json:"title"`
						URL      string `json:"url"`
						Created  string `json:"createdAt"`
						Updated  string `json:"updatedAt"`
						Comments struct {
							Count int64 `json:"totalCount"`
						} `json:"comments"`
					} `json:"discussion"`
				} `json:"repository"`
			} `json:"data"`
		}
		body := map[string]any{"query": githubDiscussionMetadataQuery, "variables": map[string]any{"owner": owner, "repo": repo, "number": in.ID}}
		if err = read(http.MethodPost, "/graphql", body, &result); err != nil {
			return nil, err
		}
		if len(result.Errors) != 0 || result.Data.Repository == nil || result.Data.Repository.Discussion == nil {
			return nil, errors.New("GitHub discussion metadata is unavailable")
		}
		r := result.Data.Repository
		d := r.Discussion
		repositoryName, private = r.Name, r.Private
		expected := fmt.Sprintf("https://github.com/%s/%s/discussions/%d", owner, repo, in.ID)
		if d.Number != in.ID || d.ID == "" || !strings.EqualFold(d.URL, expected) || d.Title == "" || len(d.Title) > 1024 || d.Comments.Count < 0 {
			return nil, errors.New("GitHub discussion metadata identity mismatch")
		}
		item = map[string]any{"nodeId": d.ID, "number": d.Number, "title": d.Title, "url": d.URL, "createdAt": d.Created, "updatedAt": d.Updated, "commentCount": d.Comments.Count}
	} else {
		var r struct {
			Name    string `json:"full_name"`
			Private *bool  `json:"private"`
		}
		if err = read(http.MethodGet, path, nil, &r); err != nil {
			return nil, err
		}
		repositoryName, private = r.Name, r.Private
		segment := "issues"
		if in.Resource == "pull_request" {
			segment = "pulls"
		}
		var d struct {
			ID          string          `json:"node_id"`
			Number      int64           `json:"number"`
			Title       string          `json:"title"`
			URL         string          `json:"html_url"`
			State       string          `json:"state"`
			Created     string          `json:"created_at"`
			Updated     string          `json:"updated_at"`
			Comments    int64           `json:"comments"`
			PullRequest json.RawMessage `json:"pull_request"`
		}
		if err = read(http.MethodGet, fmt.Sprintf("%s/%s/%d", path, segment, in.ID), nil, &d); err != nil {
			return nil, err
		}
		urlSegment := "issues"
		if in.Resource == "pull_request" {
			urlSegment = "pull"
		}
		expected := fmt.Sprintf("https://github.com/%s/%s/%s/%d", owner, repo, urlSegment, in.ID)
		if d.Number != in.ID || d.ID == "" || !strings.EqualFold(d.URL, expected) || d.Title == "" || len(d.Title) > 1024 || d.Comments < 0 || (in.Resource == "issue" && len(d.PullRequest) > 0 && string(d.PullRequest) != "null") {
			return nil, errors.New("GitHub task metadata identity mismatch")
		}
		item = map[string]any{"nodeId": d.ID, "number": d.Number, "title": d.Title, "url": d.URL, "state": d.State, "createdAt": d.Created, "updatedAt": d.Updated, "commentCount": d.Comments}
	}
	if private == nil || !strings.EqualFold(repositoryName, owner+"/"+repo) {
		return nil, errors.New("GitHub repository metadata identity or visibility is unavailable")
	}
	return map[string]any{"applied": false, "readOnly": true, "capability": "governance", "credentialMaterialReturned": false,
		"result":                     map[string]any{"resource": in.Resource, "repository": map[string]any{"nameWithOwner": repositoryName, "isPrivate": *private}, "item": item, "projection": "metadata-only"},
		"installationTokenExpiresAt": expires.UTC().Format(time.RFC3339), "auditRef": fmt.Sprintf("github-governance://%s%s/%s/%d", id.Subject, path, in.Resource, in.ID)}, nil
}
