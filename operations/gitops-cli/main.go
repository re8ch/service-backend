package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"time"

	"github.com/fluxcd/pkg/oci"
	"github.com/google/go-containerregistry/pkg/crane"
	"github.com/google/go-containerregistry/pkg/name"
	"github.com/spf13/pflag"
)

const usage = `gitops artifact push <oci-url> --path <path> --source <url> --revision <revision> [--annotation key=value] [--reproducible] [--output json]
gitops artifact pull <oci-url>@sha256:<digest> --output <directory>`

var digestReference = regexp.MustCompile(`@sha256:[0-9a-f]{64}$`)

type stringList []string

func (values *stringList) String() string { return strings.Join(*values, ",") }

func (values *stringList) Type() string { return "key=value" }

func (values *stringList) Set(value string) error {
	*values = append(*values, value)
	return nil
}

type pushOptions struct {
	path         string
	source       string
	revision     string
	annotations  stringList
	reproducible bool
	output       string
	insecure     bool
}

type pushResult struct {
	URL        string `json:"url"`
	Repository string `json:"repository"`
	Tag        string `json:"tag"`
	Digest     string `json:"digest"`
}

func artifactURL(value string) (string, error) {
	if !strings.HasPrefix(value, "oci://") {
		return "", errors.New("artifact reference must start with oci://")
	}
	parsed, err := oci.ParseArtifactURL(value)
	if err != nil {
		return "", err
	}
	return parsed, nil
}

func annotationMap(values []string) (map[string]string, error) {
	result := make(map[string]string, len(values))
	for _, value := range values {
		key, item, found := strings.Cut(value, "=")
		if !found || key == "" || item == "" {
			return nil, fmt.Errorf("invalid annotation %q, expected key=value", value)
		}
		result[key] = item
	}
	return result, nil
}

func pushArtifact(ctx context.Context, reference string, options pushOptions) (pushResult, error) {
	if options.path == "" || options.source == "" || options.revision == "" {
		return pushResult{}, errors.New("--path, --source and --revision are required")
	}
	info, err := os.Stat(options.path)
	if err != nil || (!info.IsDir() && !info.Mode().IsRegular()) {
		return pushResult{}, fmt.Errorf("artifact path must be an existing file or directory: %w", err)
	}
	parsed, err := artifactURL(reference)
	if err != nil {
		return pushResult{}, err
	}
	annotations, err := annotationMap(options.annotations)
	if err != nil {
		return pushResult{}, err
	}
	metadata := oci.Metadata{Source: options.source, Revision: options.revision, Annotations: annotations}
	if options.reproducible {
		metadata.Created = time.Unix(0, 0).UTC().Format(time.RFC3339)
	}
	clientOptions := oci.DefaultOptions()
	if options.insecure {
		clientOptions = append(clientOptions, crane.Insecure)
	}
	digestURL, err := oci.NewClient(clientOptions).Push(ctx, parsed, options.path, oci.WithPushMetadata(metadata))
	if err != nil {
		return pushResult{}, fmt.Errorf("push artifact: %w", err)
	}
	digest, err := name.NewDigest(digestURL)
	if err != nil {
		return pushResult{}, fmt.Errorf("parse pushed digest: %w", err)
	}
	tag, err := name.NewTag(parsed)
	if err != nil {
		return pushResult{}, fmt.Errorf("artifact push requires a tag: %w", err)
	}
	return pushResult{
		URL:        "oci://" + digestURL,
		Repository: digest.Repository.Name(),
		Tag:        tag.TagStr(),
		Digest:     digest.DigestStr(),
	}, nil
}

func pullArtifact(ctx context.Context, reference, output string, insecure bool) error {
	if output == "" {
		return errors.New("--output is required")
	}
	if !digestReference.MatchString(reference) {
		return errors.New("artifact pull requires an immutable @sha256 digest")
	}
	info, err := os.Stat(output)
	if err != nil || !info.IsDir() {
		return fmt.Errorf("output must be an existing directory: %w", err)
	}
	parsed, err := artifactURL(reference)
	if err != nil {
		return err
	}
	clientOptions := oci.DefaultOptions()
	if insecure {
		clientOptions = append(clientOptions, crane.Insecure)
	}
	if _, err := oci.NewClient(clientOptions).Pull(ctx, parsed, output); err != nil {
		return fmt.Errorf("pull artifact: %w", err)
	}
	return nil
}

func pushCommand(ctx context.Context, args []string, stdout io.Writer) error {
	flags := pflag.NewFlagSet("artifact push", pflag.ContinueOnError)
	flags.SetOutput(io.Discard)
	flags.SetInterspersed(true)
	options := pushOptions{}
	timeout := 10 * time.Minute
	flags.StringVar(&options.path, "path", "", "artifact file or directory")
	flags.StringVar(&options.source, "source", "", "source repository URL")
	flags.StringVar(&options.revision, "revision", "", "source revision")
	flags.Var(&options.annotations, "annotation", "OCI annotation key=value")
	flags.Var(&options.annotations, "annotations", "OCI annotation key=value")
	flags.BoolVar(&options.reproducible, "reproducible", false, "use the Unix epoch creation time")
	flags.StringVar(&options.output, "output", "", "output format; only json is supported")
	flags.BoolVar(&options.insecure, "insecure-registry", false, "allow an HTTP registry")
	flags.DurationVar(&timeout, "timeout", timeout, "registry operation timeout")
	if err := flags.Parse(args); err != nil {
		return err
	}
	remaining := flags.Args()
	if len(remaining) != 1 {
		return errors.New("artifact push requires exactly one OCI reference")
	}
	if options.output != "json" {
		return errors.New("--output json is required for machine-readable release evidence")
	}
	operationContext, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	result, err := pushArtifact(operationContext, remaining[0], options)
	if err != nil {
		return err
	}
	encoder := json.NewEncoder(stdout)
	encoder.SetIndent("", "  ")
	return encoder.Encode(result)
}

func pullCommand(ctx context.Context, args []string) error {
	flags := pflag.NewFlagSet("artifact pull", pflag.ContinueOnError)
	flags.SetOutput(io.Discard)
	flags.SetInterspersed(true)
	output := ""
	insecure := false
	timeout := 10 * time.Minute
	flags.StringVar(&output, "output", "", "existing extraction directory")
	flags.BoolVar(&insecure, "insecure-registry", false, "allow an HTTP registry")
	flags.DurationVar(&timeout, "timeout", timeout, "registry operation timeout")
	if err := flags.Parse(args); err != nil {
		return err
	}
	remaining := flags.Args()
	if len(remaining) != 1 {
		return errors.New("artifact pull requires exactly one OCI reference")
	}
	operationContext, cancel := context.WithTimeout(ctx, timeout)
	defer cancel()
	return pullArtifact(operationContext, remaining[0], filepath.Clean(output), insecure)
}

func run(ctx context.Context, args []string, stdout io.Writer) error {
	if len(args) < 2 || args[0] != "artifact" {
		return errors.New(usage)
	}
	switch args[1] {
	case "push":
		return pushCommand(ctx, args[2:], stdout)
	case "pull":
		return pullCommand(ctx, args[2:])
	default:
		return errors.New(usage)
	}
}

func main() {
	if err := run(context.Background(), os.Args[1:], os.Stdout); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
}
