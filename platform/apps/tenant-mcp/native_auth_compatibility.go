package main

import (
	"encoding/base64"
	"encoding/json"
	"strings"
)

// Diagnostic comparison with the reviewed re8ch-native contract. Parsed claims
// never authorize a request: identityFrom already verified the user session.
const nativeToolHiveAudience = "2981225a-da08-5aaa-9e84-8fd151696113"

type nativeAuthCompatibility struct {
	ClaimMetadataOnly        bool   `json:"claimMetadataOnly"`
	TokenFormat              string `json:"tokenFormat"`
	SigningClass             string `json:"signingClass,omitempty"`
	IssuerMatchesDBRW        bool   `json:"issuerMatchesDbRw"`
	NativeAudienceMatches    bool   `json:"nativeAudienceMatches"`
	AuthenticatedAudience    bool   `json:"authenticatedAudience"`
	NativeClientClaimMatches bool   `json:"nativeClientClaimMatches"`
}

// Return fixed classifications, never credentials, arbitrary claims or errors.
func describeNativeAuthCompatibility(token string) nativeAuthCompatibility {
	result := nativeAuthCompatibility{ClaimMetadataOnly: true, TokenFormat: "opaque"}
	parts := strings.Split(token, ".")
	if len(parts) != 3 {
		return result
	}
	var header struct {
		Alg string `json:"alg"`
	}
	var claims struct {
		Iss      string `json:"iss"`
		Aud      any    `json:"aud"`
		ClientID string `json:"client_id"`
	}
	decode := func(raw string, out any) bool {
		value, err := base64.RawURLEncoding.DecodeString(raw)
		return err == nil && json.Unmarshal(value, out) == nil
	}
	if !decode(parts[0], &header) || !decode(parts[1], &claims) {
		result.TokenFormat = "unrecognized"
		return result
	}
	result.TokenFormat = "jwt"
	switch header.Alg {
	case "RS256", "RS384", "RS512", "ES256", "ES384", "ES512", "EdDSA":
		result.SigningClass = "asymmetric"
	case "HS256", "HS384", "HS512":
		result.SigningClass = "symmetric"
	default:
		result.SigningClass = "other"
	}
	result.IssuerMatchesDBRW = claims.Iss == "https://db-rw.re8ch.com/auth/v1"
	matches := func(wanted string) bool {
		switch values := claims.Aud.(type) {
		case string:
			return values == wanted
		case []any:
			for _, v := range values {
				if text, ok := v.(string); ok && text == wanted {
					return true
				}
			}
		}
		return false
	}
	result.NativeAudienceMatches = matches(nativeToolHiveAudience)
	result.AuthenticatedAudience = matches("authenticated")
	result.NativeClientClaimMatches = claims.ClientID == nativeToolHiveAudience
	return result
}
