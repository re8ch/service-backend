# Design standards

**English** | [简体中文](README.zh-CN.md)

Three surfaces, three design languages. Each one is judged by the same rule:
**inside its own design language, show as much of the content as that language can express.**
A Wiki page uses every diagram, table and callout GitHub can render. A
discussion uses the structure that gets a question answered. A website uses
every channel a reader or a machine can use: language, theme, metadata.

| Surface | Reader | Design language | Standard |
| --- | --- | --- | --- |
| Wiki | Operators and contributors who read deeply | GitHub-flavoured Markdown at full strength: Mermaid, tables, alerts, math, collapsible detail | [wiki.md](wiki.md) |
| Discussions | People asking, proposing and announcing | Conversation: categories, forms, answers, reactions | [discussions.md](discussions.md) |
| Website | First-time visitors, search engines and AI agents | Brand pages: multilingual, light and dark, machine-readable | [website.md](website.md) |

```mermaid
flowchart LR
  src["re8ch/service-backend<br/>operations/github-presence/design"] -->|github-presence content| org["&lt;org&gt;/.github<br/>docs/design + DISCUSSION_TEMPLATE"]
  org -->|default community files| repo["every repository<br/>without its own templates"]
  src -->|agent-rules-sync| agents["AGENTS.md / CLAUDE.md<br/>in every repository"]
  repo --> wiki["Wiki"] & disc["Discussions"]
  wiki -->|build-live| site["Brand website"]
  disc -->|allowlisted categories| site
```

## How the standards reach every organization

- The source is `re8ch/service-backend` `operations/github-presence/design/`. Edit
  it there; copies in organization `.github` repositories are overwritten.
- `github-presence.yml` (mode `content`) opens one pull request per enterprise
  organization in `<org>/.github` with `docs/design/` and
  `.github/DISCUSSION_TEMPLATE/`. The agent-merge-broker merges it when green.
- Discussion forms in `<org>/.github` are GitHub's organization-wide defaults: every
  repository that has no `.github/DISCUSSION_TEMPLATE/` of its own uses them.
- Agents in every repository read the standards through the managed
  agent-operating-rules block in `AGENTS.md`.

## Conformance

`python3 operations/github-presence/design/check_site.py https://example.org/en/ ...`
checks the machine-checkable website rules (languages, hreflang, theme,
metadata, sitemap, robots). Wiki rendering parity is covered by each brand
site's `scripts/test-live.mjs`.
