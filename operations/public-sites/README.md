# Public website governance

`inventory/public-sites.yaml` is the reviewed desired-state registry for public
websites. It links each logical site to its repository and independently
deployable global or China delivery surfaces. It contains identifiers only;
credentials and DNS verification values stay in their existing secret stores.

Validate and reconcile it with the read-only EdgeOne/ESA/Cloudflare snapshot:

```sh
python operations/public-sites/validate.py
python operations/public-sites/reconcile.py
python operations/public-sites/shared_cdn.py --output shared-cdn-evidence.json
python operations/public-sites/runtime.py plan
```

Project the reviewed catalog into a provider-free payload for the corporate
Products page and shared Footer:

```sh
python operations/public-sites/project_brand_portfolio.py --check
python operations/public-sites/project_brand_portfolio.py
```

`public-brand-portfolio.json` is deterministic and includes the SHA-256 of the
exact reviewed catalog input. Missing lifecycle is projected as `active` with
`source: default`; an explicitly declared active lifecycle remains distinguishable
with `source: catalog`. Consumers must use the projected visibility flags instead
of inferring lifecycle from deployment health. Provider observations never enter
this projection.

The generated `platform/headlamp/public-site-governance.yaml` is consumed by the
Headlamp Public Edge plugin. Provider refresh is observation-only and must run
before reconciliation when a fresh cloud snapshot is required.

Quality profiles are advisory. Build, test, upload, and post-upload artifact
integrity may fail a release; Lighthouse, accessibility, SEO, GEO, and content
scores must not be configured as required GitHub checks.

Navigator and Footer are selected through `spec.sharedShell`. The release is
immutable and identical across global and China builds; only the reviewed asset
origin changes by region. Product builds must compose URLs from that release
and must never resolve `/dist/current`, unversioned `/dist`, or another mutable
alias. `shared_cdn.py` verifies MIME safety, immutable caching and exact digests
for both regions before a shared-shell upgrade is adopted.

## Static delivery contract

A static frontend has only two release shapes:

1. `direct`: the repository already contains the files to publish.
2. `compiled`: run the declared build command and publish its output directory.

Both shapes finish by replacing the target bucket or static-site project with
the output directory. A static site is not packaged as a container and does not
use Harbor or Kubernetes GitOps merely to copy files. Use the provider-native
path selected by `publish.tool`:

- `storage-file-api` or `firebase-cli` for the shared storage/file API and
  Firebase-backed buckets;
- `tencent-cos-api` for Tencent COS through COSCLI, the Tencent COS SDK/API,
  or the shared file API;
- `aliyun-ossutil` for Aliyun OSS;
- `cloudflare-wrangler` for Cloudflare Pages, Workers Static Assets, or R2.

The publisher synchronizes the complete output and removes objects absent from
the new output (`replace: true`). It must verify the uploaded entry document
before declaring success. Credentials stay in the selected protected runner or
environment and are never copied into the product repository.

Provider configuration is separate from ordinary content publication. Change
CORS, CSP/response headers, custom domains, cache rules, redirects, rewrites,
or EdgeOne/ESA/Cloudflare routing only when the site requires them, through the
provider's reviewed configuration path. A content-only release must not rewrite
those controls.

## Runtime verification layers

Runtime evidence is deliberately split instead of treating a successful build
as proof that users can reach a site:

- Origin verification is a provider readback receipt bound to the catalog
  origin, the full source revision, immutable artifact digest, and the SHA-256
  of the uploaded `index.html`. Validate it with `runtime.py verify-origin`.
- Edge verification resolves the public hostname, validates the TLS chain and
  remaining lifetime, then checks every path in the catalog health profile.
  The scheduled `public-site-runtime-verify` workflow retains the JSON evidence.
- Browser verification is a separate gate because hydration, viewport,
  reduced-motion and WebGL failures cannot be inferred from HTTP success.

An origin receipt is evidence only after the publishing repository reads the
object back from the declared provider. A locally built file or an edge response
must never be relabeled as origin evidence.

If a frontend requires a server process, SSR, private credentials, queues,
database access, or a coupled backend, it is not a static-site release. Deploy
that runtime with the provider-native runtime CLI or the digest-pinned
Kubernetes GitOps contract instead.

## Allocation policy

- Allocate one origin bucket or Cloudflare project per independently released
  site deployment.
- Multiple hostnames may share an origin only when artifact, owner, cache,
  cleanup, and rollback policy are identical.
- RE8CH-family China sites default to COS + EdgeOne. Existing `ynzs.com` family
  sites remain on OSS + ESA unless a reviewed migration says otherwise.
- Prefer Cloudflare Pages for pure global static sites and Workers when edge
  routing or request logic is part of the site.

## Immutable release workflow

Product repositories call `reusable-static-site-build.yml` at an immutable
service-backend commit. The workflow checks out the caller, runs its declared
build exactly once and retains a deterministic archive with
`release-manifest.json`. The manifest binds the site and deployment IDs to the
product source SHA, the Git revision containing the reviewed brand catalog, the
exact catalog file SHA-256, build configuration and bundle SHA-256. Global and
China builds therefore remain distinct configurations while sharing review
provenance.

Promotion and rollback call `reusable-static-site-select.yml` with the original
workflow run ID, artifact name and accepted bundle SHA-256. Selection runs in
the protected target Environment, downloads the retained artifact and rejects
tampering before returning its verified identity. The provider job must then
download that same run, artifact and digest; it must never rebuild source.

Caller workflows pin both reusable workflows to a full commit SHA. A minimal
caller shape is:

```yaml
jobs:
  build-global:
    uses: re8ch/service-backend/.github/workflows/reusable-static-site-build.yml@<full-sha>
    secrets: inherit
    with:
      site_id: example
      deployment_id: global
      build_config: global-production
      brand_catalog_git_sha: <reviewed-catalog-git-sha>
      brand_catalog_sha256: <reviewed-public-sites-file-sha256>
      build_command: npm run build
      output_directory: dist
      artifact_name: example-global-${{ github.sha }}

  select-global:
    uses: re8ch/service-backend/.github/workflows/reusable-static-site-select.yml@<full-sha>
    with:
      source_run_id: <accepted-build-run-id>
      artifact_name: <accepted-artifact-name>
      expected_sha256: <accepted-bundle-sha256>
      target_environment: global-production
```

The reusable build maps the caller repository's approved GA4 and PostHog
variables plus inherited Cloudflare/PostHog secrets into the build step.
Callers must use `secrets: inherit`; China build commands remain responsible for
clearing third-party analytics values before producing their isolated bundle.

The same selection path handles rollback by choosing an earlier accepted run
and digest. Provider credentials remain exclusively in the protected
Environment used by the deployment job.
