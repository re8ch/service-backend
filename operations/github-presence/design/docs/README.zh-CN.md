# 设计规范

[English](README.md) | **简体中文**

三个界面，三套设计语言。每一套都用同一条原则来衡量：
**在自己的设计语言之内，把这门语言能表达的内容展现到最大。**
Wiki 页面用上 GitHub 能渲染的所有图表、表格和提示块；Discussion 用最容易得到答复的结构；
网站用上读者和机器能用的每一个通道：语言、主题、元数据。

| 界面 | 读者 | 设计语言 | 规范 |
| --- | --- | --- | --- |
| Wiki | 需要深入阅读的运维者和贡献者 | 全力使用 GitHub 风格 Markdown：Mermaid、表格、提示块、公式、折叠细节 | [wiki.zh-CN.md](wiki.zh-CN.md) |
| Discussions | 提问、提议和发布公告的人 | 对话：分类、表单、答案、表情回应 | [discussions.zh-CN.md](discussions.zh-CN.md) |
| 网站 | 首次访问者、搜索引擎和 AI 智能体 | 品牌页面：多语言、明暗主题、机器可读 | [website.zh-CN.md](website.zh-CN.md) |

```mermaid
flowchart LR
  src["re8ch/service-backend<br/>operations/github-presence/design"] -->|github-presence content| org["&lt;org&gt;/.github<br/>docs/design + DISCUSSION_TEMPLATE"]
  org -->|组织默认社区文件| repo["所有没有自带模板的仓库"]
  src -->|agent-rules-sync| agents["每个仓库的<br/>AGENTS.md / CLAUDE.md"]
  repo --> wiki["Wiki"] & disc["Discussions"]
  wiki -->|build-live| site["品牌官网"]
  disc -->|白名单分类| site
```

## 规范如何到达每个组织

- 源头是 `re8ch/service-backend` 的 `operations/github-presence/design/`，只在这里修改；
  各组织 `.github` 仓库里的副本会被覆盖。
- `github-presence.yml`（`content` 模式）在每个企业组织的 `<org>/.github` 开一个 PR，
  写入 `docs/design/` 和 `.github/DISCUSSION_TEMPLATE/`，CI 绿后由 agent-merge-broker 合并。
- `<org>/.github` 里的 Discussion 表单是 GitHub 的组织级默认值：
  自己没有 `.github/DISCUSSION_TEMPLATE/` 的仓库都会使用它们。
- 每个仓库的智能体通过 `AGENTS.md` 里受管的 agent-operating-rules 段落读到这些规范。

## 一致性检查

`python3 operations/github-presence/design/check_site.py https://example.org/en/ ...`
检查网站规范里可由机器检查的条目（语言、hreflang、主题、元数据、sitemap、robots）。
Wiki 渲染一致性由各品牌站的 `scripts/test-live.mjs` 覆盖。
