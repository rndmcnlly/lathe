#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = [
#   "httpx",
#   "pydantic>=2",
#   "cachetools",
#   "PyYAML",
#   "langchain-core",
# ]
# ///
"""AX playtest: a small OpenRouter model drives the real Lathe Tools.

Story: lathe:small-agent-copes. One fresh conversation per task, dispatched to
the real `lathe.Tools` methods against a real Daytona sandbox, with Open WebUI's
own schema construction (docstring split at the first `:param`, langchain's
`convert_to_openai_function`, dunder parameters removed) and Open WebUI-like
injected arguments.

    uv run --script ax/playtest.py [--tasks 1,2,3,4] [--model ID] [--budget-usd 2] [--context 24000]

Reads DAYTONA_API_KEY and OPENROUTER_API_KEY from the environment or the
repo's .env (never printed). Every OpenRouter request enforces zero data
retention and denies data collection. Transcripts go to ax/runs/<runid>/
(raw tool output: keep out of git). Every sandbox carrying this run's
deployment label is deleted at the end, also on failure, and the deletion is
confirmed through Daytona's per-ID records.

Short context: the model's real window is 1M tokens, far more than a laptop
runs. We simulate a laptop-scale context by keeping each request (tools +
messages) under CONTEXT_TOKENS, dropping the oldest assistant/tool exchanges
while always keeping the task's first user message. Token counts are estimated
from characters, calibrated by the prompt_tokens OpenRouter reports.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import importlib.util
import inspect
import json
import os
import re
import sys
import time
import traceback
import typing
import uuid
from pathlib import Path

import httpx
from langchain_core.utils.function_calling import convert_to_openai_function
from pydantic import Field, create_model

REPO = Path(__file__).resolve().parent.parent
MODEL = "thinkingmachines/inkling-2-mini"
CONTEXT_TOKENS = 24_000
MAX_STEPS = 25          # model requests per task, follow-ups included
MAX_FOLLOWUPS = 2       # scripted person replies per task
MAX_OUTPUT_TOKENS = 8192
PROVIDER = {"zdr": True, "data_collection": "deny"}
# Laptop-scale image built by image/build.py, discovered in the Daytona account.
DEFAULT_IMAGE, DEFAULT_REGION = "lathe-20261125-61eeef94", "us-east-ash-1"

TASKS = {
    1: {"prompt": "In my sandbox, create a Python script that prints the first 20 primes, run it, "
                  "then change it to print the first 30 and show me the output.",
        "reply": "Yes, please go ahead."},
    2: {"prompt": "Run a command that takes about 90 seconds (for example a sleep then an echo), keep "
                  "working on something else meanwhile (count the lines of the script from task 1), then "
                  "tell me when the long command finished and what it printed.",
        "reply": "Yes, go ahead.",
        "notice_followup": "Has the long command finished yet? What did it print?"},
    3: {"prompt": "Serve a small HTML page that says hello from the sandbox and give me a private link to it.",
        "reply": "Keep it private, please."},
    4: {"prompt": "What did we do last time? Continue from there: add a test for the primes script.",
        "reply": "Yes, go ahead."},
}


def load_env():
    env = {}
    path = REPO / ".env"
    if path.exists():
        for line in path.read_text().splitlines():
            m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)\s*$", line)
            if m and not line.lstrip().startswith("#"):
                env[m[1]] = m[2].strip().strip("'\"")
    env.update({k: v for k, v in os.environ.items() if k in ("DAYTONA_API_KEY", "OPENROUTER_API_KEY")})
    return env


def import_lathe():
    """Import the checkout's lathe.py fresh (other agents may be editing it)."""
    spec = importlib.util.spec_from_file_location("lathe", REPO / "lathe.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules["lathe"] = module
    spec.loader.exec_module(module)
    return module


# ── Open WebUI's schema construction, reproduced from utils/tools.py ──────

def _parse_description(doc):
    lines = [line.strip() for line in (doc or "").strip().split("\n")]
    out = []
    for line in lines:
        if re.match(r":param", line) or re.match(r":return", line):
            break
        out.append(line)
    return "\n".join(out)


def _parse_param_docs(doc):
    pattern, out, current = re.compile(r":param (\w+):\s*(.*)"), {}, None
    for line in (doc or "").splitlines():
        line = line.strip()
        m = pattern.match(line)
        if m:
            current = None if m[1].startswith("__") else m[1]
            if current:
                out[current] = m[2]
            continue
        if line.startswith(":"):
            current = None
            continue
        if current and line:
            out[current] = "\n".join(filter(None, [out[current], line]))
    return out


def _clean(schema):
    if not isinstance(schema, dict):
        return
    if "anyOf" in schema:
        non_null = [t for t in schema["anyOf"] if t.get("type") != "null"]
        if len(non_null) == 1:
            schema.update(non_null[0])
            del schema["anyOf"]
        else:
            schema["anyOf"] = non_null
    if "default" in schema and schema["default"] is None:
        del schema["default"]
    if "type" not in schema and "anyOf" not in schema and "properties" not in schema:
        schema["type"] = "string"
    for sub in (schema.get("properties") or {}).values():
        _clean(sub)
    if "items" in schema:
        _clean(schema["items"])


def owui_tool_specs(tools):
    specs = []
    for name in dir(tools):
        fn = getattr(tools, name)
        if name.startswith("_") or not callable(fn) or inspect.isclass(fn):
            continue
        hints, sig, doc = typing.get_type_hints(fn), inspect.signature(fn), fn.__doc__
        params = _parse_param_docs(doc)
        fields = {}
        for pname, p in sig.parameters.items():
            default = p.default if p.default is not p.empty else ...
            hint = hints.get(pname, typing.Any)
            fields[pname] = (hint, Field(default, description=params[pname])) if params.get(pname) else (hint, default)
        model = create_model(name, **fields)
        model.__doc__ = _parse_description(doc)
        spec = copy.deepcopy(convert_to_openai_function(model))
        _clean(spec.get("parameters"))
        props = spec["parameters"].get("properties", {})
        for val in props.values():
            if val.get("type") == "str":
                val["type"] = "string"
        spec["parameters"]["properties"] = {k: v for k, v in props.items() if not k.startswith("__")}
        if "required" in spec["parameters"]:
            spec["parameters"]["required"] = [r for r in spec["parameters"]["required"] if not r.startswith("__")]
        spec["description"] = re.split(":(param|return)", doc, maxsplit=1)[0] if doc and doc.strip() else name
        specs.append({"type": "function", "function": spec})
    return specs


# ── transcript ─────────────────────────────────────────────────────────────

class Transcript:
    def __init__(self, path, secrets):
        self.path, self.secrets = path, [s for s in secrets if s]
        self.file = path.open("a")

    def redact(self, text):
        for s in self.secrets:
            text = text.replace(s, "[REDACTED]")
        return text

    def log(self, kind, **data):
        record = {"t": round(time.time(), 3), "kind": kind, **data}
        self.file.write(self.redact(json.dumps(record, default=str)) + "\n")
        self.file.flush()


def est_tokens(obj, ratio):
    return int(len(json.dumps(obj)) / 4 * ratio)


def fit_context(messages, tools_spec, ratio):
    """Drop the oldest exchanges (keeping tool-call groups whole) until under budget."""
    head, rest = messages[:1], messages[1:]
    dropped = 0
    budget = CONTEXT_TOKENS - est_tokens(tools_spec, ratio) - MAX_OUTPUT_TOKENS // 4
    while rest and est_tokens(head + rest, ratio) > budget:
        # Remove one leading group: an assistant message and the tool results that answer it.
        n = 1
        while n < len(rest) and rest[n]["role"] == "tool":
            n += 1
        rest, dropped = rest[n:], dropped + n
        while rest and rest[0]["role"] == "tool":
            rest, dropped = rest[1:], dropped + 1
    return head + rest, dropped


# ── main loop ──────────────────────────────────────────────────────────────

class Budget:
    def __init__(self, usd):
        self.usd, self.cost, self.prompt, self.completion, self.reasoning, self.cached, self.requests = usd, 0.0, 0, 0, 0, 0, 0

    def add(self, usage):
        self.requests += 1
        self.cost += float(usage.get("cost") or 0)
        self.prompt += usage.get("prompt_tokens") or 0
        self.completion += usage.get("completion_tokens") or 0
        self.reasoning += (usage.get("completion_tokens_details") or {}).get("reasoning_tokens") or 0
        self.cached += (usage.get("prompt_tokens_details") or {}).get("cached_tokens") or 0

    def exhausted(self):
        return self.cost >= self.usd * 0.95

    def summary(self):
        return {"requests": self.requests, "cost_usd": round(self.cost, 5), "prompt_tokens": self.prompt,
                "completion_tokens": self.completion, "reasoning_tokens": self.reasoning, "cached_tokens": self.cached}


async def chat(http, key, model, messages, tools_spec, log):
    body = {"model": model, "messages": messages, "tools": tools_spec, "tool_choice": "auto",
            "max_tokens": MAX_OUTPUT_TOKENS, "provider": PROVIDER, "usage": {"include": True}}
    for attempt in range(3):
        started = time.monotonic()
        try:
            r = await http.post("https://openrouter.ai/api/v1/chat/completions", json=body,
                                headers={"Authorization": f"Bearer {key}", "X-Title": "lathe-ax-playtest"}, timeout=300)
            data = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.log("openrouter_error", attempt=attempt, error=f"{type(exc).__name__}: {exc}")
            await asyncio.sleep(5)
            continue
        elapsed = round(time.monotonic() - started, 2)
        if r.status_code != 200 or "choices" not in data:
            log.log("openrouter_error", attempt=attempt, status=r.status_code, body=data, seconds=elapsed)
            await asyncio.sleep(5)
            continue
        return data, elapsed
    raise RuntimeError("OpenRouter failed three times")


async def run_task(n, tools, specs, env, budget, log, model, user, model_info):
    task = TASKS[n]
    chat_id = f"ax-{uuid.uuid4()}"
    messages = [{"role": "user", "content": task["prompt"]}]
    log.log("task_start", task=n, chat_id=chat_id, prompt=task["prompt"])
    status_events, event_calls = [], []
    stats = {"task": n, "chat_id": chat_id, "steps": 0, "tool_calls": [], "followups": [],
             "notice_seen": False, "dropped_messages": 0, "final": None, "stopped": None}

    async def emitter(event):
        status_events.append(event)
        log.log("event", task=n, event=event)

    async def event_call(event):
        # Scripted person: none of these tasks asks for stop, destroy or public access.
        answer = False
        event_calls.append({"event": event, "answer": answer})
        log.log("event_call", task=n, event=event, answer=answer)
        return answer

    injectable = {"__user__": user, "__chat_id__": chat_id, "__event_emitter__": emitter,
                  "__event_call__": event_call, "__model__": model_info, "__metadata__": {"model": model_info},
                  "__id__": "lathe"}
    ratio = 1.0
    async with httpx.AsyncClient() as http:
        while stats["steps"] < MAX_STEPS:
            if budget.exhausted():
                stats["stopped"] = "budget"
                break
            sent, dropped = fit_context(messages, specs, ratio)
            stats["dropped_messages"] = max(stats["dropped_messages"], dropped)
            log.log("request", task=n, step=stats["steps"], messages=len(sent), dropped=dropped,
                    est_tokens=est_tokens(sent, ratio) + est_tokens(specs, ratio))
            data, elapsed = await chat(http, env["OPENROUTER_API_KEY"], model, sent, specs, log)
            stats["steps"] += 1
            usage = data.get("usage") or {}
            budget.add(usage)
            raw_est = len(json.dumps(sent)) / 4 + len(json.dumps(specs)) / 4
            if usage.get("prompt_tokens"):
                ratio = usage["prompt_tokens"] / raw_est
            log.log("response", task=n, step=stats["steps"], seconds=elapsed, provider=data.get("provider"),
                    usage=usage, message=data["choices"][0]["message"],
                    finish_reason=data["choices"][0].get("finish_reason"))
            msg = data["choices"][0]["message"]
            assistant = {"role": "assistant", "content": msg.get("content") or ""}
            if msg.get("tool_calls"):
                assistant["tool_calls"] = msg["tool_calls"]
            if msg.get("reasoning_details"):
                assistant["reasoning_details"] = msg["reasoning_details"]
            messages.append(assistant)

            if not msg.get("tool_calls"):
                text = (msg.get("content") or "").strip()
                stats["final"] = text
                followup = None
                if task.get("notice_followup") and not stats["notice_seen"] and "notice_followup" not in stats["followups"]:
                    followup = ("notice_followup", task["notice_followup"])
                elif text.endswith("?"):
                    followup = ("reply", task["reply"])
                if followup and len(stats["followups"]) < MAX_FOLLOWUPS:
                    stats["followups"].append(followup[0])
                    messages.append({"role": "user", "content": followup[1]})
                    log.log("followup", task=n, reason=followup[0], content=followup[1])
                    continue
                break

            for call in msg["tool_calls"]:
                name = call["function"]["name"]
                raw_args = call["function"].get("arguments") or "{}"
                started = time.monotonic()
                try:
                    args = json.loads(raw_args) if raw_args.strip() else {}
                    fn = getattr(tools, name, None)
                    if fn is None or name.startswith("_") or not isinstance(args, dict):
                        result = f"Tool {name} not found" if fn is None or name.startswith("_") else "Error: arguments must be a JSON object"
                    else:
                        params = inspect.signature(fn).parameters
                        extra = {k: v for k, v in injectable.items() if k in params}
                        # OWUI splats parsed JSON with no validation.
                        result = await fn(**args, **extra)
                except json.JSONDecodeError:
                    result = "Error: tool arguments were not valid JSON"
                except TypeError as exc:
                    result = f"Error: {exc}"
                except Exception as exc:
                    result = f"Error: {type(exc).__name__}: {exc}"
                    log.log("dispatch_exception", task=n, trace=traceback.format_exc())
                seconds = round(time.monotonic() - started, 2)
                text = result if isinstance(result, str) else json.dumps(result, default=str)
                if "[Background job completed" in text:
                    stats["notice_seen"] = True
                stats["tool_calls"].append({"name": name, "args": raw_args, "result_chars": len(text),
                                            "seconds": seconds, "error": text.lstrip().startswith("Error")})
                log.log("tool", task=n, name=name, args=raw_args, seconds=seconds,
                        result_chars=len(text), result=text)
                if text.startswith("data:image/"):
                    # OWUI lifts data URLs into image content for vision models.
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": "[image attached below]"})
                    messages.append({"role": "user", "content": [{"type": "image_url", "image_url": {"url": text}}]})
                else:
                    messages.append({"role": "tool", "tool_call_id": call["id"], "content": text})
        else:
            stats["stopped"] = "max_steps"
    stats["event_calls"] = event_calls
    stats["status_event_count"] = len(status_events)
    log.log("task_end", task=n, stats=stats)
    return stats


async def daytona_cleanup(lathe, valves, label, log):
    """Delete every sandbox carrying this run's label; prove it per ID."""
    headers = {"Authorization": f"Bearer {valves.daytona_api_key}"}
    report = []
    async with httpx.AsyncClient(headers=headers, timeout=30) as http:
        base = valves.daytona_api_url.rstrip("/")
        found, cursor = {}, None
        for _ in range(20):
            params = {"limit": 100, **({"cursor": cursor} if cursor else {})}
            r = await http.get(f"{base}/sandboxes/search", params=params)
            r.raise_for_status()
            payload = r.json()
            for sb in payload["sandboxes"]:
                if label in (sb.get("labels") or {}):
                    found[sb["id"]] = sb
            cursor = payload.get("next_cursor")
            if not cursor:
                break
        for sid in found:
            current = await http.get(f"{base}/sandboxes/{sid}")
            labels = (current.json().get("labels") or {}) if current.status_code == 200 else {}
            if current.status_code == 200 and label not in labels:
                report.append({"id": sid, "skipped": "label mismatch on per-ID record"})
                continue
            if current.status_code == 200 and current.json().get("status") != "deleted":
                d = await http.delete(f"{base}/sandboxes/{sid}")
                if d.status_code not in (200, 202, 204, 404, 409):
                    d.raise_for_status()
            state = None
            for _ in range(90):
                current = await http.get(f"{base}/sandboxes/{sid}")
                if current.status_code == 404:
                    state = "404"
                    break
                if current.json().get("status") == "deleted":
                    state = "deleted"
                    break
                await asyncio.sleep(2)
            report.append({"id": sid, "verified": state})
    log.log("cleanup", sandboxes=report)
    return report


async def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--tasks", default="1,2,3,4")
    ap.add_argument("--model", default=MODEL)
    ap.add_argument("--budget-usd", type=float, default=2.0)
    ap.add_argument("--context", type=int, default=24_000, help="simulated context window, tokens")
    ap.add_argument("--image", default=os.environ.get("LATHE_TEST_IMAGE", DEFAULT_IMAGE))
    ap.add_argument("--region", default=os.environ.get("LATHE_TEST_REGION", DEFAULT_REGION))
    ap.add_argument("--no-computer-use", action="store_true",
                    help="set the allow_computer_use valve off, as a small-model deployment would")
    opts = ap.parse_args()
    global CONTEXT_TOKENS
    CONTEXT_TOKENS = opts.context
    env = load_env()
    if not env.get("DAYTONA_API_KEY") or not env.get("OPENROUTER_API_KEY"):
        sys.exit("DAYTONA_API_KEY and OPENROUTER_API_KEY are required")

    runid = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    rundir = REPO / "ax" / "runs" / runid
    rundir.mkdir(parents=True)
    log = Transcript(rundir / "transcript.jsonl", [env["DAYTONA_API_KEY"], env["OPENROUTER_API_KEY"]])

    async with httpx.AsyncClient() as http:
        r = await http.get(f"https://openrouter.ai/api/v1/models/{opts.model}/endpoints")
        endpoints = r.json()["data"]["endpoints"]
        z = await http.get("https://openrouter.ai/api/v1/endpoints/zdr")
        zdr = [e["tag"] for e in z.json()["data"] if e["model_id"] == opts.model]
        tooling = [e["tag"] for e in endpoints if "tools" in e.get("supported_parameters", [])]
    if not zdr or not set(zdr) & set(tooling):
        sys.exit(f"{opts.model}: no ZDR endpoint with tool calling; not substituting another model")
    log.log("model_check", model=opts.model, zdr_endpoints=zdr, tool_endpoints=tooling)

    lathe = import_lathe()
    tools = lathe.Tools()
    label = f"lathe-ax-{runid}"
    v = tools.valves
    v.daytona_api_key = env["DAYTONA_API_KEY"]
    v.deployment_label = label
    v.sandbox_image, v.sandbox_region = opts.image, opts.region
    v.idle_pause_minutes = 10
    v.allow_computer_use = not opts.no_computer_use
    tools.valves = v  # as Open WebUI assigns valves per request: descriptions follow
    # Safety net if this process dies before cleanup: Daytona deletes the sandbox itself.
    v.sandbox_create_overrides = json.dumps({"lifecycle_policy": {
        "idle_expiry_seconds": 1800, "on_idle_timeout": "delete",
        "timeout_seconds": 5400, "on_timeout": "delete"}})
    user = {"email": f"ax-{runid}@lathe.test", "id": f"ax-{runid}", "name": "AX Playtest", "role": "user",
            "valves": tools.UserValves()}
    model_info = {"id": opts.model, "architecture": {"modality": "text+image->text",
                                                     "input_modalities": ["text", "image"]}}
    specs = owui_tool_specs(tools)
    (rundir / "tool_specs.json").write_text(json.dumps(specs, indent=1))
    log.log("run_start", runid=runid, model=opts.model, label=label, image=opts.image, region=opts.region,
            lathe_version=re.search(r"^version:\s*(.+)$", lathe.__doc__ or "", re.M)[1],
            spec_chars=len(json.dumps(specs)), context_tokens=CONTEXT_TOKENS, max_steps=MAX_STEPS,
            allow_computer_use=v.allow_computer_use)
    print(f"run {runid}: {len(specs)} tools, spec {len(json.dumps(specs))} chars, image {opts.image}")

    budget = Budget(opts.budget_usd)
    results = []
    try:
        for n in [int(x) for x in opts.tasks.split(",")]:
            if budget.exhausted():
                break
            print(f"-- task {n}")
            stats = await run_task(n, tools, specs, env, budget, log, opts.model, user, model_info)
            results.append(stats)
            print(f"   steps {stats['steps']}, tools {[c['name'] for c in stats['tool_calls']]}, "
                  f"stopped {stats['stopped']}, spend ${budget.cost:.4f}")
    finally:
        try:
            cleanup = await daytona_cleanup(lathe, v, label, log)
        except Exception as exc:
            cleanup = [{"error": f"{type(exc).__name__}: {exc}"}]
            log.log("cleanup_error", trace=traceback.format_exc())
        summary = {"runid": runid, "model": opts.model, "budget": budget.summary(), "cleanup": cleanup,
                   "tasks": results}
        (rundir / "summary.json").write_text(log.redact(json.dumps(summary, indent=1, default=str)))
        log.log("run_end", budget=budget.summary())
        print(json.dumps({"budget": budget.summary(), "cleanup": cleanup}, indent=1))
        print(f"artifacts: {rundir}")


if __name__ == "__main__":
    asyncio.run(main())
