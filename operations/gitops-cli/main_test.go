package main

import (
	"context"
	"crypto/sha256"
	"fmt"
	"io"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/google/go-containerregistry/pkg/registry"
)

func TestArtifactRoundTrip(t *testing.T) {
	server := httptest.NewServer(registry.New())
	t.Cleanup(server.Close)
	host := strings.TrimPrefix(server.URL, "http://")
	source := t.TempDir()
	want := []byte("immutable cloud ssa bundle\n")
	if err := os.WriteFile(filepath.Join(source, "release.bundle"), want, 0o600); err != nil {
		t.Fatal(err)
	}
	result, err := pushArtifact(context.Background(), "oci://"+host+"/re8ch/release:fixture", pushOptions{
		path: source, source: "https://github.com/re8ch/service-backend", revision: "main@sha1:1111111111111111111111111111111111111111",
		annotations: []string{"delivery.re8ch.com/release-id=fixture"}, reproducible: true, insecure: true,
	})
	if err != nil {
		t.Fatal(err)
	}
	if !digestReference.MatchString("oci://" + result.Repository + "@" + result.Digest) {
		t.Fatalf("push returned a mutable reference: %#v", result)
	}
	second, err := pushArtifact(context.Background(), "oci://"+host+"/re8ch/release:fixture-2", pushOptions{
		path: source, source: "https://github.com/re8ch/service-backend", revision: "main@sha1:1111111111111111111111111111111111111111",
		annotations: []string{"delivery.re8ch.com/release-id=fixture"}, reproducible: true, insecure: true,
	})
	if err != nil {
		t.Fatal(err)
	}
	if second.Digest != result.Digest {
		t.Fatalf("reproducible pushes changed digest: %s != %s", result.Digest, second.Digest)
	}
	output := t.TempDir()
	if err := pullArtifact(context.Background(), "oci://"+result.Repository+"@"+result.Digest, output, true); err != nil {
		t.Fatal(err)
	}
	got, err := os.ReadFile(filepath.Join(output, "release.bundle"))
	if err != nil {
		t.Fatal(err)
	}
	if fmt.Sprintf("%x", sha256.Sum256(got)) != fmt.Sprintf("%x", sha256.Sum256(want)) {
		t.Fatal("artifact payload changed during OCI round trip")
	}
}

func TestPullRejectsMutableReference(t *testing.T) {
	if err := pullArtifact(context.Background(), "oci://ghcr.io/re8ch/example:latest", t.TempDir(), false); err == nil {
		t.Fatal("mutable reference was accepted")
	}
}

func TestAnnotationsRequireValues(t *testing.T) {
	if _, err := annotationMap([]string{"invalid"}); err == nil {
		t.Fatal("invalid annotation was accepted")
	}
}

func TestPushRequiresMachineReadableEvidence(t *testing.T) {
	err := pushCommand(context.Background(), []string{
		"oci://example.invalid/re8ch/release:test", "--path", t.TempDir(),
		"--source", "https://github.com/re8ch/service-backend", "--revision", "main@sha1:1111111111111111111111111111111111111111",
	}, io.Discard)
	if err == nil || !strings.Contains(err.Error(), "--output json") {
		t.Fatalf("push did not fail closed before registry access: %v", err)
	}
}
