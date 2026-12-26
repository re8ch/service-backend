# Wiki design standard

**English** | [简体中文](wiki.zh-CN.md)

A Wiki page is read slowly and returned to often. Use the full strength of
GitHub-flavoured Markdown: whenever a diagram, table, callout or formula shows
something better than a paragraph, use it. Prose connects the elements; it does
not replace them.

> [!IMPORTANT]
> Use only what GitHub renders natively. No raw HTML layout, no screenshots of
> text or diagrams, no external embeds. Everything must read correctly on
> github.com, in the Wiki clone and on the product website.

## Choose the element by the shape of the content

| Content shape | Element | Syntax |
| --- | --- | --- |
| Steps, decisions, data flow | Flowchart | ` ```mermaid ` `flowchart LR` |
| Who calls whom, in order | Sequence diagram | `sequenceDiagram` |
| Lifecycle, phases, controller states | State diagram | `stateDiagram-v2` |
| Data model, CRDs, schemas | Entity or class diagram | `erDiagram`, `classDiagram` |
| Roadmap, release train, migration window | Gantt or timeline | `gantt`, `timeline` |
| Share of a whole | Pie chart | `pie` |
| Trend, benchmark series, before/after | XY chart | `xychart-beta` |
| Options, compatibility, flags, limits | Table | pipes, with `:--:` alignment |
| A caveat the reader must not miss | Alert | `> [!NOTE]` `[!TIP]` `[!IMPORTANT]` `[!WARNING]` `[!CAUTION]` |
| Long logs, full manifests, optional depth | Collapsible section | `<details><summary>…</summary>` |
| Formula, capacity model, SLO maths | Math | `$…$`, `$$…$$`, ` ```math ` |
| Commands and configuration | Fenced code with a language | ` ```bash `, ` ```yaml `, ` ```diff ` |
| Checklists, upgrade steps | Task list | `- [ ]` / `- [x]` |
| Sources and side remarks | Footnotes | `text[^1]` and `[^1]: source` |
| Keys to press | Keyboard | `<kbd>Ctrl</kbd>` |
| Build, release and health state | Badges | shields.io image linked to its source of truth |

### Alerts

Use at most one alert per screen, and pick by consequence:
`NOTE` background the reader may skip, `TIP` a better way, `IMPORTANT` needed to
succeed, `WARNING` risk of an outage or data loss, `CAUTION` an action that cannot
be undone. Never stack alerts.

### Diagrams

- One idea per diagram, at most about 15 nodes. Split larger ones.
- Label every edge that is not obvious. Use the same node names as the code.
- Add `accTitle:` and `accDescr:` so screen readers and machines get the meaning.
- Do not set colours or themes in the diagram; the renderer picks light or dark.

### Benchmarks and measurements

Every benchmark result has the same four parts, in this order:

1. **Environment** table: hardware, cluster size, versions, date.
2. **Result** table: one row per case, units in the header, best value in bold.
3. **Chart**: `xychart-beta` bar or line when there are three or more points.
4. **Reproduce**: the exact commands in a collapsed `<details>` block.

```mermaid
xychart-beta
  title "Example: p99 latency by node count"
  x-axis [3, 5, 9, 17]
  y-axis "p99 ms" 0 --> 40
  bar [12, 14, 19, 31]
```

## Page structure

1. `# Title` (the file name with hyphens).
2. One or two sentences saying what the page answers. The website uses this as
   the page description, so it must stand alone.
3. An "at a glance" element: a diagram or table that summarises the page.
4. `##` sections, never deeper than `####`.
5. "See also" links to related pages.

`Home.md` is the index and starts with the product's badges. `_Sidebar.md`
lists every page in reading order. Pages are named `Title-With-Hyphens.md`; a
translation is a complete copy named `Title-With-Hyphens.zh-CN.md`, kept section
for section in step with the English page.

## Writing for people and machines

- Short sentences, one idea per paragraph, active voice, present tense.
- Never put information only in an image. Diagrams are Mermaid text, not
  pictures, so search engines and agents can read them.
- Images: SVG where possible, alt text always. Provide light and dark variants
  with `<picture>` and `prefers-color-scheme` when the image has a background.
- Link to the source of truth (the file, the release, the contract) rather than
  copying it.

## Where the Wiki lives

The `wiki/` directory of the product repository is the reviewed source;
`wiki-sync.yml` mirrors it to the GitHub Wiki on merge. The product website
renders the same pages.

| Element | github.com | Product website |
| --- | --- | --- |
| Headings, lists, task lists, tables, code, links, images | Yes | Yes |
| Mermaid (all diagram types above) | Yes | Yes, in the reader's theme |
| Alerts | Yes | Yes |
| `<details>`, `<summary>`, `<kbd>`, `<sub>`, `<sup>`, `<br>` | Yes | Yes (only these tags) |
| Math | Yes | Yes |
| Footnotes | Yes | Yes |
| GeoJSON, TopoJSON, STL | Yes | Shown as code with a link to GitHub; avoid |
