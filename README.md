# Issue Triage Agent (Sentry Agent Tracing)

A small agent that reads the open issues of a public GitHub repo, asks Claude to classify each one
(bug, feature or question, severity 1-5, next action), and sends every model call, tool call and token
count to [Sentry Agent Tracing](https://docs.sentry.io/platforms/python/agent-tracing/).

It has two modes so you can see what Sentry shows you about a slow, wasteful agent and about its fix:

| mode | what it does |
|---|---|
| `naive` | one tool call for the list, then per issue: fetch the issue, fetch its comments, and one model call with the full body and every comment |
| `batched` | one list call, then one model call with titles and the first 500 characters of each body |

## Run it
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
export SENTRY_DSN=https://<key>@o<org>.ingest.sentry.io/<project>   # free Developer plan is enough
export GITHUB_TOKEN=$(gh auth token)                                 # optional, raises the GitHub rate limit
.venv/bin/python agent.py cli/cli --n 8 --mode naive
.venv/bin/python agent.py cli/cli --n 8 --mode batched
```
The model is called through the `claude` CLI in print mode (`claude -p`, `TRIAGE_MODEL=haiku` by default, override
the binary with `CLAUDE_BIN`). Its JSON result carries real token usage and cost, which the agent copies onto the spans.

## How it is instrumented
The SDK is `sentry-sdk` 3.1 for Python with manual Agent Tracing spans (the model runs in a subprocess, so no auto-instrumentation applies):

* `gen_ai.invoke_agent` wraps the whole run
* `gen_ai.chat` for every model call, with `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, messages and response text
* `gen_ai.execute_tool` for every GitHub call, with tool name, input and output

## Results on `cli/cli`, 8 open issues (same model, haiku)
| | spans | wall time | model calls | cost |
|---|---|---|---|---|
| naive | 83 | 64.5 s (1.07 min trace) | 8, 1.6K to 4K tokens each | $0.0046 |
| batched | 9 | 10.0 s | 1, 2.6K in + 981 out | $0.0010 |

Screenshots of the traces are in [`docs/`](docs/).

## License
MIT
