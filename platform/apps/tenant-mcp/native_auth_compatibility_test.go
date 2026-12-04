package main

import (
	"encoding/base64"
	"encoding/json"
	"strings"
	"testing"
)

func TestNativeAuthCompatibilityNeverReturnsCredentialOrIdentity(t *testing.T) {
	jwt := func(header, payload string) string {
		return base64.RawURLEncoding.EncodeToString([]byte(header)) + "." + base64.RawURLEncoding.EncodeToString([]byte(payload)) + ".private-signature"
	}
	for _, test := range []struct {
		name, token, format, signing    string
		native, generic, client, issuer bool
	}{
		{"supabase access", jwt(`{"alg":"HS256"}`, `{"iss":"https://db-rw.re8ch.com/auth/v1","aud":"authenticated","client_id":"2981225a-da08-5aaa-9e84-8fd151696113","sub":"private-subject","email":"private@example.test"}`), "jwt", "symmetric", false, true, true, true},
		{"native access", jwt(`{"alg":"RS256"}`, `{"iss":"https://db-rw.re8ch.com/auth/v1","aud":["2981225a-da08-5aaa-9e84-8fd151696113"]}`), "jwt", "asymmetric", true, false, false, true},
		{"other issuer", jwt(`{"alg":"ES256"}`, `{"iss":"https://other.example","aud":"other","client_id":"private-client"}`), "jwt", "asymmetric", false, false, false, false},
		{"opaque", "private-opaque-credential", "opaque", "", false, false, false, false},
		{"malformed", "bad.bad.bad", "unrecognized", "", false, false, false, false},
	} {
		t.Run(test.name, func(t *testing.T) {
			got := describeNativeAuthCompatibility(test.token)
			if got.TokenFormat != test.format || got.SigningClass != test.signing || got.NativeAudienceMatches != test.native || got.AuthenticatedAudience != test.generic || got.NativeClientClaimMatches != test.client || got.IssuerMatchesDBRW != test.issuer || !got.ClaimMetadataOnly {
				t.Fatalf("unexpected classifications: %+v", got)
			}
			raw, _ := json.Marshal(got)
			for _, private := range []string{test.token, "private-subject", "private@example.test", "private-client", "private-signature", nativeToolHiveAudience} {
				if strings.Contains(string(raw), private) {
					t.Fatal("credential or identity was returned")
				}
			}
		})
	}
}
