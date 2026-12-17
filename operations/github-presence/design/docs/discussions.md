# Discussions design standard

**English** | [简体中文](discussions.zh-CN.md)

Discussions are where people ask, propose, show and announce. A good thread is
easy to find, easy to answer and ends with a visible outcome. These rules
combine GitHub's own guidance with the habits of long-running open-source
communities on GitHub, Discourse and Discord.

## Where a conversation belongs

```mermaid
flowchart TD
  start([I have something to say]) --> q{What is it?}
  q -->|A question| qa["Q&A discussion"]
  q -->|An idea or design proposal| idea["Ideas discussion"]
  q -->|A confirmed bug or scoped task| issue["Issue"]
  q -->|A change to the code| pr["Pull request"]
  q -->|A security problem| sec["Private advisory (SECURITY.md)"]
  q -->|Quick chat| chat["Chat, then summarise back into a discussion"]
  idea -->|Agreed and scoped| issue
  qa -->|Turns out to be a bug| issue
```

Chat (Discord, Slack, WeChat) is fast but not searchable. Anything decided or
answered there is written back into a discussion so the next person can find it.

## Categories

Every repository uses GitHub's default category slugs, so the shared forms
apply without any setup.

| Category | Format | Who opens | Outcome |
| --- | --- | --- | --- |
| 📣 Announcements | Announcement | Maintainers only | Pinned while current, then unpinned |
| 🙏 Q&A | Question and answer | Anyone | An answer is marked |
| 💡 Ideas | Open discussion | Anyone | Becomes an Issue, or is closed with the reason |
| 🙌 Show and tell | Open discussion | Anyone | Shown on the product website |
| 🗳️ Polls | Poll | Maintainers | Result summarised in a comment |
| 💬 General | Open discussion | Anyone | Anything else; move it when it fits a category |

The product website shows Announcements, Q&A, Ideas, Show and tell and Polls.
Agent dispatch threads (marker `agenttown-dispatch`) are never shown.

## Writing a post

- **Search first.** Link related discussions and issues.
- **Title is the question or the claim**, specific enough to be found:
  "How do I pin the PublicEdge chart to a digest?", not "Help".
- **One topic per thread.** Open a new thread rather than changing the subject.
- **Give context once, completely:** versions, environment, what you tried,
  what happened, what you expected. Use the form; it asks for exactly this.
- **Text, not screenshots,** for logs, YAML and commands, in fenced code blocks.
  Put long output in `<details>`.
- **Don't ask to ask.** State the question directly.
- **One language per post,** English or Simplified Chinese. Reply in the
  language of the post.
- **No bumping.** Use reactions instead of "+1" comments, and do not @-mention
  maintainers to speed things up.
- **Reply in the thread** that you are answering, so the conversation stays
  readable.
- **Close the loop.** When you have your answer, mark it. When you find the
  answer yourself, post it and mark it.

## Maintainer practice

- First response within three working days, even if it is only a pointer.
- Mark the answer in Q&A when the asker has not done so within a week.
- When an idea is agreed, open an Issue, link both ways and close the discussion
  as resolved. When it is declined, say why and close it as outdated.
- Pin at most four discussions. Unpin announcements when they stop being current.
- Lock threads that are resolved and old, not threads that are uncomfortable.
- Moderate by the Code of Conduct: hide spam and off-topic comments with the
  right reason, and explain once in public when a thread is locked.
- Agents post only through their own identity and say that they are an agent.

## Forms

The forms in `.github/DISCUSSION_TEMPLATE/` (`announcements.yml`, `q-a.yml`,
`ideas.yml`, `show-and-tell.yml`, `general.yml`) are the organization defaults.
A repository may add its own forms; they replace the defaults for that
repository only. Polls cannot have forms.
