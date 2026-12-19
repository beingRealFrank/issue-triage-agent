---
title: What Sentry Agent Tracing showed me about my issue triage agent
published: false
tags: devchallenge, sentrychallenge, ai, python
---

*This is a submission for the [DEV x Sentry Agent Tracing Challenge](https://dev.to/challenges/sentry-2026-12-02)*

## What I Built
An issue triage agent. It reads the open issues of a public GitHub repo, asks Claude (Haiku, called through the `claude` CLI in print mode) to classify each one (bug, feature or question, severity 1 to 5, next action), and prints the result. It is meant for maintainers who want a first pass over the issue list. The harness is about 130 lines of Python with the Sentry SDK; it has two modes, `naive` and `batched`, so the traces can show what a slow agent looks like and what the fix changes.

## Demo
Video: https://youtu.be/l3WkXblufls
Code and run instructions: https://github.com/beingRealFrank/issue-triage-agent

## Code
https://github.com/beingRealFrank/issue-triage-agent (MIT)

## How I Traced My Agent with Sentry
`sentry-sdk` 3.1 for Python. The model runs in a subprocess, so nothing is auto-instrumented and I used manual Agent Tracing spans:

- `gen_ai.invoke_agent` around the whole run
- `gen_ai.chat` around every model call, with `gen_ai.request.model`, messages, response text and `gen_ai.usage.input_tokens` / `output_tokens` (the CLI's JSON result carries real token counts and cost)
- `gen_ai.execute_tool` around every GitHub call, with tool name, input and output

Model calls, tool calls and token usage then show up in Sentry's Agents view, on the LLM Calls tab and in each trace's Agent Activity tab.

## What the Traces Showed
Eight open issues from `cli/cli`, same model both times.

| | spans | wall time | model calls | cost |
|---|---|---|---|---|
| naive | 83 | 64.5 s | 8 (1.6K to 4K tokens each) | $0.0046 |
| batched | 9 | 10.0 s | 1 (2.6K in, 981 out) | $0.0010 |

**Performance.** The naive waterfall is a staircase: per issue, a GitHub call for the issue, another for its comments, then a 6 to 9 second model call, all in series. Every model call re-sends a full issue body plus all comments (up to 4K tokens) to get a one-line answer back. In the batched run, GitHub time all but disappears and the single model call is dominated by output tokens (981 of them), so output length, not input, is now the lever to pull next.

**What went wrong.** My first run triaged 3 of the 6 issues I asked for. The `invoke_agent` span showed `issues_requested=6`, but only 3 `execute_tool github_get_issue` spans, so I looked at the list call and remembered that GitHub's issues endpoint also returns pull requests. They were using up the page. The fix was to over-fetch and filter. The same run also showed my parser nesting each result in another list, which I only noticed by reading the stored response text on the `gen_ai.chat` spans.

**The fix.** One list call, then one model call over titles and the first 500 characters of each body. 83 spans became 9, 64.5 s became 10 s, and cost fell by about 78%.

## Traces and Screenshots
Agents overview:
![Sentry Agents view](https://raw.githubusercontent.com/beingRealFrank/issue-triage-agent/main/docs/agents.png)

Naive waterfall:
![Naive run waterfall](https://raw.githubusercontent.com/beingRealFrank/issue-triage-agent/main/docs/trace-naive-waterfall.png)

Naive run, agent activity (tokens per call):
![Naive agent activity](https://raw.githubusercontent.com/beingRealFrank/issue-triage-agent/main/docs/trace-naive-ai-spans.png)

Batched run, agent activity:
![Batched agent activity](https://raw.githubusercontent.com/beingRealFrank/issue-triage-agent/main/docs/trace-batched-ai-spans.png)
