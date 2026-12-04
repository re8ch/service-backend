package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
)

const oauthInstanceClass = "integration.oauth.application.v1"

func oauthInstanceBinding(tenant, ref string, instance map[string]any) (string, string, error) {
	meta, spec, status := object(instance["metadata"]), object(instance["spec"]), object(instance["status"])
	name, err := resourceName(tenant, ref)
	uid, client := asString(meta, "uid"), asString(object(status["access"]), "clientRef")
	if err != nil || asString(meta, "name") != name || uid == "" || asString(spec, "tenantRef") != tenant ||
		asString(spec, "serviceClass") != oauthInstanceClass || asString(spec, "planRef") != "public-pkce" ||
		asString(status, "phase") != "Ready" || !oauthApplicationID.MatchString(client) {
		return "", "", errors.New("a Ready public PKCE OAuth instance with its provider clientRef is required")
	}
	return "binding://" + tenant + "/provider/" + uid, client, nil
}

func oauthInstanceOperations() []map[string]any {
	return []map[string]any{
		{"name": "application.describe", "description": "Read this instance's existing public HTTPS OAuth application; never registers another client.", "inputSchema": map[string]any{"type": "object", "properties": map[string]any{}, "additionalProperties": false}, "readOnly": true},
		{"name": "application.lifecycle.set", "description": "Preview or set this instance's existing application active or suspended using an exact instance-bound plan.", "inputSchema": map[string]any{"type": "object", "additionalProperties": false, "required": []string{"lifecycle", "idempotencyKey"}, "properties": map[string]any{
			"lifecycle":      map[string]any{"type": "string", "enum": []string{"active", "suspended"}},
			"idempotencyKey": map[string]any{"type": "string", "minLength": 8, "maxLength": 128},
			"apply":          map[string]any{"type": "boolean", "default": false},
			"planHash":       map[string]any{"type": "string", "pattern": "^[0-9a-f]{64}$"},
		}}, "readOnly": false},
	}
}

func oauthInstanceApplication(ctx context.Context, id identity, ref, binding string, instance map[string]any) (oauthApplicationRegistration, error) {
	if err := requireActiveOrganization(ctx, id); err != nil {
		return oauthApplicationRegistration{}, err
	}
	expected, client, err := oauthInstanceBinding(id.Tenant, ref, instance)
	if err != nil {
		return oauthApplicationRegistration{}, err
	}
	if binding != expected {
		return oauthApplicationRegistration{}, errors.New("bindingRef does not belong to the selected OAuth instance")
	}
	app, err := readOAuthRegistration(ctx, id, client)
	if err != nil {
		return app, err
	}
	if app.Owner != id.Tenant || app.ClientType != "public" || !app.PKCERequired ||
		(app.Lifecycle != "active" && app.Lifecycle != "suspended") || len(app.RedirectURIs) == 0 {
		return app, errors.New("OAuth provider application does not match the active organization's supported instance")
	}
	for _, redirect := range app.RedirectURIs {
		if !exactOAuthHTTPS(redirect) {
			return app, errors.New("OAuth instance supports exact HTTPS redirects only")
		}
	}
	return app, nil
}

func oauthInstancePlan(ref, binding, nativePlan string) (string, error) {
	return canonicalHash(map[string]any{"provider": oauthInstanceClass, "resourceRef": ref, "bindingRef": binding, "nativePlanHash": nativePlan})
}

func (s *server) oauthInstanceCapabilities(ctx context.Context, id identity, input serviceInstanceCapabilitiesInput, instance map[string]any) (any, error) {
	if _, err := oauthInstanceApplication(ctx, id, input.ResourceRef, input.BindingRef, instance); err != nil {
		return nil, err
	}
	return map[string]any{"resourceRef": input.ResourceRef, "bindingRef": input.BindingRef, "serviceClass": oauthInstanceClass,
		"operations": oauthInstanceOperations(), "credentialMaterialReturned": false}, nil
}

func (s *server) oauthInstanceInvoke(ctx context.Context, id identity, input serviceInstanceInvokeInput, instance map[string]any) (any, error) {
	app, err := oauthInstanceApplication(ctx, id, input.ResourceRef, input.BindingRef, instance)
	if err != nil {
		return nil, err
	}
	result := map[string]any{"resourceRef": input.ResourceRef, "bindingRef": input.BindingRef, "serviceClass": oauthInstanceClass, "credentialMaterialReturned": false}
	switch input.Operation {
	case "application.describe":
		if len(input.Arguments) != 0 {
			return nil, errors.New("application.describe accepts no arguments")
		}
		result["application"] = map[string]any{"applicationId": app.ID, "clientId": app.ClientID, "ownerOrgRef": app.Owner, "name": app.Name,
			"clientType": app.ClientType, "pkceRequired": app.PKCERequired, "lifecycle": app.Lifecycle, "redirectUris": app.RedirectURIs, "clientUri": app.ClientURI}
		return result, nil
	case "application.lifecycle.set":
		var args struct {
			Lifecycle      string `json:"lifecycle"`
			IdempotencyKey string `json:"idempotencyKey"`
			Apply          bool   `json:"apply"`
			PlanHash       string `json:"planHash"`
		}
		raw, _ := json.Marshal(input.Arguments)
		decoder := json.NewDecoder(bytes.NewReader(raw))
		decoder.DisallowUnknownFields()
		if decoder.Decode(&args) != nil || decoder.Decode(new(any)) != io.EOF {
			return nil, errors.New("unsupported OAuth instance lifecycle arguments")
		}
		in := oauthLifecycleInput{ApplicationID: app.ID, Lifecycle: args.Lifecycle, IdempotencyKey: args.IdempotencyKey}
		ctx = context.WithValue(ctx, identityKey{}, id)
		preview, err := setOAuthApplicationLifecycle(ctx, in)
		if err != nil {
			return nil, err
		}
		nativeHash := preview["planHash"].(string)
		plan, err := oauthInstancePlan(input.ResourceRef, input.BindingRef, nativeHash)
		if err != nil {
			return nil, err
		}
		if args.Apply {
			if args.PlanHash != plan {
				prior := "active"
				if args.Lifecycle == "active" {
					prior = "suspended"
				}
				nativePrior, _ := oauthLifecyclePlan(id, id.Tenant, in, prior)
				replayPlan, _ := oauthInstancePlan(input.ResourceRef, input.BindingRef, nativePrior)
				if app.Lifecycle != args.Lifecycle || args.PlanHash != replayPlan {
					return nil, errors.New("apply requires the exact selected instance lifecycle plan")
				}
				nativeHash = nativePrior
			}
			if err := requireActiveOrganization(ctx, id); err != nil {
				return nil, err
			}
			in.Apply = true
			in.PlanHash = nativeHash
			preview, err = setOAuthApplicationLifecycle(ctx, in)
			if err != nil {
				return nil, err
			}
			plan = args.PlanHash
		}
		for key, value := range preview {
			result[key] = value
		}
		result["planHash"] = plan
		return result, nil
	default:
		return nil, errors.New("operation is not published by the OAuth instance")
	}
}
