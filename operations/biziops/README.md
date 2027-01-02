# BiziOps observations

This directory turns the existing public-site catalog into recurring business
observations. It deliberately does not introduce another browser event
collector. Each source remains authoritative for the facts it already owns.

`sources.yaml` records how facts can be read from Cloudflare, Google Analytics,
PostHog and other systems. `observe.py` always performs public HTTP/TLS checks
and records unconfigured provider integrations explicitly. It does not force
provider values into a shared visitor, session or page-view definition.

For `re8ch.com`, three independent authorities are queried:

- Cloudflare GraphQL Analytics preserves the zone query and native
  `httpRequests1dGroups` response for edge requests, caching, page views,
  unique visitors and threats. It adds no browser request.
- Google Analytics 4 Data API preserves each `runReport` request and response
  for acquisition, content, geography/device and event reports.
- PostHog preserves the native HogQL, query endpoint and response for every
  project visible to the read-only organization token.

The Markdown report prints each provider's evidence independently. Any future
cross-provider statement must be placed under `Correlations and inferences`
and is labelled as interpretation rather than provider fact. Sentry is not
part of this observation phase.

## Video platforms

`spec.videoSources` declares one entry per video platform. Add the business's
own channels under `accounts` (`id` is the YouTube channel ID or `@handle`, or
the Bilibili numeric UID; `label` is display text). Each run reports followers,
views and video counts per account; a platform without accounts, without its
credential, or without a collector is shown as `unknown`, never `0`.

| Platform | Collector | Credential | Notes |
| --- | --- | --- | --- |
| YouTube | Data API v3 `channels.list` | `YOUTUBE_API_KEY` Actions secret | Official, free quota (10,000 units/day; one call = 1 unit). |
| Bilibili | public `x/relation/stat` | none | Unofficial; followers only; may be risk-controlled from data-centre IPs. |
| TikTok | declared | client key/secret + owner OAuth | Needs an approved Display API app. |
| 抖音 Douyin / 快手 Kuaishou | declared | open-platform app + owner OAuth | Needs mainland enterprise verification. |
| 微信视频号 | declared | — | No third-party metrics API; use the 视频号助手 export. |

## GitHub configuration

Configure these values in the repository or protected environment. Never put
their contents in Git:

| Name | Kind | Purpose |
| --- | --- | --- |
| `CLOUDFLARE_API_TOKEN` | Actions secret | Zone Analytics read access only |
| `RE8CH_CLOUDFLARE_ZONE_ID` | Actions variable | `re8ch.com` zone mapping |
| `GOOGLE_WORKLOAD_IDENTITY_PROVIDER` | Actions variable | GitHub OIDC federation provider |
| `GOOGLE_ANALYTICS_SERVICE_ACCOUNT` | Actions variable | GA4 read-only service account |
| `RE8CH_GA4_PROPERTY_ID` | Actions variable | GA4 property mapping, not measurement ID |
| `RE8CH_POSTHOG_PROJECT_ID` | Actions variable | PostHog `RE8CH Business` project (`347656`) |
| `POSTHOG_PERSONAL_API_KEY` | Actions secret | Organization/project read access only |

The Google step mints a short-lived access token through GitHub OIDC; no
long-lived Google key or expiring manually copied access token is stored.

The PostHog token discovers every accessible project and runs an aggregate
HogQL query. Project tokens and raw visitor events are never stored in Git or
artifacts.

Run locally:

```sh
python operations/biziops/observe.py \
  --output /tmp/biziops-observation.json \
  --summary /tmp/biziops-summary.md
```

The scheduled GitHub workflow uploads the JSON evidence as an artifact and
updates a rolling issue labelled `biziops-observation`. A GitHub Project can
auto-add that label without giving the workflow a broad project token.

Raw visitor events do not belong in Git. The checked-in files contain only
source declarations, acquisition status, aggregate observations and links to
the provider authority.

## Provider verification

The artifact is supporting evidence, not a replacement for the provider UI.
An operator can verify the same authority at:

- Cloudflare: `Websites > re8ch.com > Analytics & Logs > Traffic`
- GA4: the property identified by `RE8CH_GA4_PROPERTY_ID`, then `Reports` or
  `Explore`; the live site currently uses measurement ID `G-C567NVK2ZQ`
- PostHog: each project ID and `queryPath` recorded in the artifact

Compare equal time windows and dimensions, but do not expect provider totals
to match. Cloudflare counts edge traffic, GA4 applies its browser/session
semantics, and PostHog applies its own event/session semantics.

