"""Issue Triage Agent: reads open GitHub issues, classifies them with Claude, and
sends every model call, tool call and token count to Sentry Agent Tracing.

usage: python agent.py OWNER/REPO [--n 8] [--mode naive|batched]
"""
import argparse, json, os, subprocess, sys, time, urllib.request
import sentry_sdk

MODEL = os.environ.get("TRIAGE_MODEL", "haiku")
CLAUDE = os.environ.get("CLAUDE_BIN", "claude")
SYSTEM = ("You triage GitHub issues. Reply with JSON only: for each issue give "
          "{\"number\": int, \"kind\": bug|feature|question, \"severity\": 1-5, \"next_action\": short sentence}.")

sentry_sdk.init(
    dsn=os.environ["SENTRY_DSN"],
    traces_sample_rate=1.0,
    data_collection={"gen_ai": {"inputs": True, "outputs": True}},
    release=os.environ.get("RELEASE", "issue-triage-agent@1.0"),
    environment=os.environ.get("RUN_MODE", "demo"),
)


def gh(path):
    """Tool: GitHub REST call."""
    req = urllib.request.Request("https://api.github.com" + path, headers={"Accept": "application/vnd.github+json", "User-Agent": "issue-triage-agent"})
    tok = os.environ.get("GITHUB_TOKEN")
    if tok:
        req.add_header("Authorization", "Bearer " + tok)
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def tool(name, fn, **args):
    with sentry_sdk.start_span(name=f"execute_tool {name}", attributes={
            "sentry.op": "gen_ai.execute_tool", "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": name, "gen_ai.tool.input": json.dumps(args)}) as span:
        out = fn(**args)
        span.set_attribute("gen_ai.tool.output", json.dumps(out)[:2000])
        span.set_attribute("tool.result_bytes", len(json.dumps(out)))
        return out


def chat(prompt, label):
    """Model call through the claude CLI; token usage comes from its JSON result."""
    with sentry_sdk.start_span(name=f"chat {MODEL}", attributes={
            "sentry.op": "gen_ai.chat", "gen_ai.operation.name": "chat",
            "gen_ai.request.model": MODEL, "gen_ai.provider.name": "anthropic",
            "gen_ai.request.messages": json.dumps([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}])[:6000],
            "step": label}) as span:
        t0 = time.time()
        p = subprocess.run([CLAUDE, "-p", prompt, "--output-format", "json", "--model", MODEL, "--tools", "",
                            "--strict-mcp-config", "--no-session-persistence", "--disable-slash-commands",
                            "--system-prompt", SYSTEM], capture_output=True, text=True, timeout=180)
        events = json.loads(p.stdout)
        res = [e for e in events if e.get("type") == "result"][-1]
        u = res["usage"]
        inp = u["input_tokens"] + u.get("cache_creation_input_tokens", 0) + u.get("cache_read_input_tokens", 0)
        span.set_attribute("gen_ai.response.model", next(iter(res.get("modelUsage", {MODEL: 0}))))
        span.set_attribute("gen_ai.usage.input_tokens", inp)
        span.set_attribute("gen_ai.usage.output_tokens", u["output_tokens"])
        span.set_attribute("gen_ai.usage.total_tokens", inp + u["output_tokens"])
        span.set_attribute("gen_ai.usage.cache_read.input_tokens", u.get("cache_read_input_tokens", 0))
        span.set_attribute("gen_ai.response.text", res.get("result", "")[:2000])
        span.set_attribute("cost_usd", res.get("total_cost_usd", 0))
        span.set_attribute("wall_ms", int((time.time() - t0) * 1000))
        return res["result"], res


def parse(text):
    t = text.strip()
    if t.startswith("```"):
        t = t.strip("`").split("\n", 1)[1].rsplit("```", 1)[0]
    return json.loads(t)


def run(repo, n, mode):
    sentry_sdk.ai.set_conversation_id(f"{repo}-{mode}-{int(time.time())}") if hasattr(sentry_sdk, "ai") and hasattr(sentry_sdk.ai, "set_conversation_id") else None
    with sentry_sdk.start_span(name="invoke_agent issue-triage-agent", attributes={
            "sentry.op": "gen_ai.invoke_agent", "gen_ai.operation.name": "invoke_agent",
            "gen_ai.agent.name": "issue-triage-agent", "repo": repo, "mode": mode, "issues_requested": n}) as agent:
        listing = tool("github_list_issues", gh, path=f"/repos/{repo}/issues?state=open&per_page={n*3}&sort=created")  # PRs share this endpoint; over-fetch then filter
        issues = [i for i in listing if "pull_request" not in i][:n]
        results, cost, tokens = [], 0.0, 0
        if mode == "naive":
            for i in issues:  # one model call per issue, full body plus every comment
                full = tool("github_get_issue", gh, path=f"/repos/{repo}/issues/{i['number']}")
                comments = tool("github_get_comments", gh, path=f"/repos/{repo}/issues/{i['number']}/comments")
                prompt = json.dumps({"number": i["number"], "title": full["title"], "body": full.get("body") or "",
                                     "comments": [c["body"] for c in comments]})
                text, res = chat("Triage this issue:\n" + prompt, f"issue-{i['number']}")
                cost += res.get("total_cost_usd", 0)
                try:
                    r = parse(text)
                    results.extend(r if isinstance(r, list) else [r])
                except Exception as e:
                    sentry_sdk.capture_exception(e)
        else:  # batched: titles plus the first 500 chars of each body, one model call
            digest = [{"number": i["number"], "title": i["title"], "body": (i.get("body") or "")[:500]} for i in issues]
            text, res = chat("Triage these issues:\n" + json.dumps(digest), "batch")
            cost += res.get("total_cost_usd", 0)
            try:
                results = parse(text)
            except Exception as e:
                sentry_sdk.capture_exception(e)
        agent.set_attribute("issues_triaged", len(results))
        agent.set_attribute("cost_usd", cost)
        return results, cost


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("repo")
    ap.add_argument("--n", type=int, default=8)
    ap.add_argument("--mode", choices=["naive", "batched"], default="batched")
    a = ap.parse_args()
    t0 = time.time()
    out, cost = run(a.repo, a.n, a.mode)
    sentry_sdk.flush(timeout=15)
    print(json.dumps(out, indent=1)[:1500])
    print(f"\n{a.mode}: {len(out)} issues triaged in {time.time()-t0:.1f}s, model cost ${cost:.4f}")
