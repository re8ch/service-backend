# Website design standard

**English** | [简体中文](website.zh-CN.md)

A product website is the first thing a visitor, a search engine and an AI agent
sees. It shows as much as possible through every channel they use: their
language, their light or dark preference, and the metadata machines read.
Requirements marked **MUST** are checked by `check_site.py`.

## Languages

- **MUST** publish English and Simplified Chinese, each at its own URL
  (`/en/`, `/zh-CN/`). The root redirects to `/en/`.
- **MUST** set `<html lang>` to the page language (`en`, `zh-CN`).
- **MUST** link every translation with `<link rel="alternate" hreflang>`,
  including `x-default`, in the page head and in `sitemap.xml`.
- **MUST** keep each page in one language. Only the language switch may show the
  other language's name.
- The language switch keeps the reader on the same page in the other language.
- Pages generated from GitHub (Wiki, community) use the chrome of the site
  language and mark the content's own language with `lang`.

## Light and dark

- **MUST** support both themes. The default follows `prefers-color-scheme`; the
  reader's choice is saved (`localStorage` key `re8ch-product-theme`) and wins.
- **MUST** apply the theme before first paint (a small synchronous script in
  `<head>`) so there is no flash of the wrong theme.
- **MUST** declare `<meta name="color-scheme" content="light dark">` and a
  `theme-color` for each scheme with `media="(prefers-color-scheme: …)"`.
- All colours come from CSS custom properties defined once per theme. No
  hard-coded colours in components.
- Text meets WCAG 2.2 AA contrast (4.5:1, 3:1 for large text) in both themes.
- Images, diagrams and code highlighting follow the theme: `<picture>` sources
  or theme-aware SVG; Mermaid is drawn in the active theme and redrawn on switch.

## Machine-readable

- **MUST** have a unique `<title>` and `<meta name="description">` per page.
- **MUST** have `<link rel="canonical">`, Open Graph (`og:title`,
  `og:description`, `og:url`, `og:type`) and a Twitter card.
- **MUST** include JSON-LD (`WebSite`, `WebPage`/`TechArticle`, and
  `SoftwareSourceCode` with the repository and licence).
- **MUST** serve `sitemap.xml` (with hreflang alternates) and `robots.txt`
  pointing to it.
- **SHOULD** serve `llms.txt`: a short Markdown map of the site for AI agents.
- Content is static HTML: readable with JavaScript off. JavaScript only adds
  interaction.
- Semantic landmarks (`header`, `nav`, `main`, `footer`), exactly one `h1`,
  headings in order, stable URLs and a real 404 page.

## Accessibility and performance

- Keyboard reachable, visible focus, alt text, `prefers-reduced-motion` honoured.
- Largest Contentful Paint under 2.5 s and layout shift under 0.1 on a mid-range
  phone. Versioned asset URLs; no third-party trackers.

## Brand and content

- Use the shared RE8CH navigator and footer (`brand-assets.re8ch.com`); pass the
  current theme and language to them.
- Wiki, Discussions and Releases are rendered from GitHub, not copied. Wiki pages
  render every element in the [Wiki standard](wiki.md) table that is marked for
  the website.

## How the three standards differ

| | Wiki | Discussions | Website |
| --- | --- | --- | --- |
| Goal | Depth and precision | Answers and decisions | First impression and discovery |
| Maximise | Diagrams, tables, callouts, maths | Structure of each post, visible outcome | Languages, themes, metadata |
| Language | English page plus optional full `.zh-CN` page | One language per post | Every page in English and Chinese |
| Theme | GitHub's | GitHub's | Light and dark, reader's choice |
| Verified by | Site renderer tests | Forms and categories | `check_site.py` |
