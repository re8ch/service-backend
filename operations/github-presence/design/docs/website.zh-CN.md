# 网站设计规范

[English](website.md) | **简体中文**

产品网站是访问者、搜索引擎和 AI 智能体最先看到的东西。它要通过对方使用的每个通道展现尽可能多的内容：
对方的语言、对方的明暗偏好，以及机器读取的元数据。标为 **MUST** 的要求由 `check_site.py` 检查。

## 语言

- **MUST** 发布英文和简体中文，各有自己的 URL（`/en/`、`/zh-CN/`）。根路径重定向到 `/en/`。
- **MUST** 把 `<html lang>` 设为页面语言（`en`、`zh-CN`）。
- **MUST** 在页面 head 和 `sitemap.xml` 中用 `<link rel="alternate" hreflang>` 链接每个译本，
  包括 `x-default`。
- **MUST** 每个页面只用一种语言。只有语言切换器可以显示另一种语言的名称。
- 语言切换器让读者停留在另一种语言的同一页面。
- 由 GitHub 生成的页面（Wiki、社区）使用站点语言的界面框架，并用 `lang` 标出内容本身的语言。

## 明暗主题

- **MUST** 同时支持两种主题。默认跟随 `prefers-color-scheme`；读者的选择会被保存
  （`localStorage` 键 `re8ch-product-theme`）并优先生效。
- **MUST** 在首次绘制前应用主题（`<head>` 中的小段同步脚本），不能先闪一下错误的主题。
- **MUST** 声明 `<meta name="color-scheme" content="light dark">`，并用
  `media="(prefers-color-scheme: …)"` 为每种主题声明 `theme-color`。
- 所有颜色来自每个主题定义一次的 CSS 自定义属性，组件里不写死颜色。
- 两种主题下文字都满足 WCAG 2.2 AA 对比度（4.5:1，大号文字 3:1）。
- 图片、图表和代码高亮跟随主题：用 `<picture>` 多源或主题感知的 SVG；Mermaid 用当前主题绘制，切换时重绘。

## 机器可读

- **MUST** 每页有唯一的 `<title>` 和 `<meta name="description">`。
- **MUST** 有 `<link rel="canonical">`、Open Graph（`og:title`、`og:description`、`og:url`、
  `og:type`）和 Twitter card。
- **MUST** 包含 JSON-LD（`WebSite`、`WebPage`/`TechArticle`，以及带仓库和许可证的
  `SoftwareSourceCode`）。
- **MUST** 提供 `sitemap.xml`（含 hreflang 译本）和指向它的 `robots.txt`。
- **SHOULD** 提供 `llms.txt`：给 AI 智能体看的一份简短 Markdown 站点地图。
- 内容是静态 HTML：关闭 JavaScript 也能读。JavaScript 只负责增加交互。
- 语义地标（`header`、`nav`、`main`、`footer`），恰好一个 `h1`，标题层级有序，URL 稳定，有真正的 404 页面。

## 无障碍与性能

- 键盘可达，焦点可见，图片有 alt 文本，尊重 `prefers-reduced-motion`。
- 在中端手机上，最大内容绘制（LCP）低于 2.5 秒，布局偏移低于 0.1。资源 URL 带版本号；不用第三方跟踪器。

## 品牌与内容

- 使用共享的 RE8CH 导航栏和页脚（`brand-assets.re8ch.com`），并把当前主题和语言传给它们。
- Wiki、Discussions 和 Releases 从 GitHub 渲染，而不是复制。Wiki 页面要渲染 [Wiki 规范](wiki.zh-CN.md)
  表格中标为官网支持的所有元素。

## 三套规范的区别

| | Wiki | Discussions | 网站 |
| --- | --- | --- | --- |
| 目标 | 深度与精确 | 答案与决定 | 第一印象与被发现 |
| 最大化 | 图表、表格、提示块、公式 | 每个帖子的结构、看得见的结果 | 语言、主题、元数据 |
| 语言 | 英文页面，可选完整的 `.zh-CN` 页面 | 每帖一种语言 | 每个页面都有英文和中文 |
| 主题 | 跟随 GitHub | 跟随 GitHub | 明暗两种，由读者选择 |
| 验证方式 | 官网渲染器测试 | 表单与分类 | `check_site.py` |
