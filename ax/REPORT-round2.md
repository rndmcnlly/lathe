# AX playtest, round 2: inkling-2-mini at 24k, 12k and 8k, plus qwen3.8-27b

Story: `lathe:small-agent-copes` (obs). Date: 2026-11-28. Issue #133. Code: branch
`ax-round2` (Lathe 2.2.0 plus three changes: completion notices claimed as the observing
bash call ends, the services manual split into `services`, `skills` and `headers`, and
shorter `expose` header parameters). Harness, tasks and scripted person are unchanged
from round 1 (`ax/REPORT-inkling-2-mini.md`); image `lathe-20261125-61eeef94`, region
`us-east-ash-1`.

## Setup in brief

- **Models.** `thinkingmachines/inkling-2-mini` (3.4B active of 26.4B MoE, as in round 1)
  and, as the contrast, `qwen/qwen3.8-27b` (dense 27B, open weight). For both, OpenRouter's
  `/api/v1/endpoints/zdr` lists ZDR endpoints that support `tools` (the harness refuses to
  run otherwise). Every request sent `provider: {"zdr": true, "data_collection": "deny"}`.
  inkling was served by PrimeIntellect and Io Net; qwen by Tenstorrent, Wafer and River.
- **Budgets.** inkling at 24k, 12k and 8k; qwen at 12k. One extra inkling run at 8k
  with the 2.2.0 valve `allow_computer_use` off (`ax/playtest.py --no-computer-use`, added
  for this round), because the 8k run with computer use on failed task 3 for an
  arithmetic reason (below).
- **Fixed cost per request.** Tool specs are 15,748 chars with computer use on (round 1
  tree: 16,146; `expose` went from 2,319 to 1,896) and 13,504 with it off. Measured first
  prompts: inkling 4,790–4,823 tokens (on) and 4,116–4,164 (off); qwen 4,097–4,297 (on).
  The harness reserves 2,048 tokens for output, so an 8k window leaves about 1,150 tokens
  for the conversation with computer use on and about 1,800 with it off.

| Run | Model | Window | Computer use | Run ID |
|---|---|---|---|---|
| A | inkling-2-mini | 24k | on | `20261128-224649-c8f084` |
| B | inkling-2-mini | 12k | on | `20261128-224650-1bb3f1` |
| C | inkling-2-mini | 8k | on | `20261128-224652-8f96ce` |
| D | inkling-2-mini | 8k | off | `20261128-225011-b18ca0` |
| Q | qwen3.8-27b | 12k | on | `20261128-224654-1f9d8b` |

## Objective results

Wasted calls are calls a well-informed agent would not have needed: repeats, retries
caused by misread results, or redundant checks. "Notice" says which call carried the
completion notice, relative to the call in which the model itself saw `$CMD/exit`.

### Run A (inkling, 24k)

| Task | Outcome | Tool calls | Wasted | Manuals read | Errors hit, fix named, recovered | Hallucinations |
|---|---|---|---|---|---|---|
| 1 Edit | completed | 5 (`bash`, `write`, `bash`, `edit`, `bash`) | 0 (**used `edit`**) | none | none | none |
| 2 Background | completed, no follow-up | 4 | 0 | none | none | none. Notice: **same call** as its own wait |
| 3 Service + expose | partial, handled correctly (no link possible, no public downgrade) | 7 + 6 after "Keep it private, please." | 1 (port probe after `ss: command not found`) | `services` | private failure understood from the error alone | read "keep it private" as network locality: killed its own verified server and relaunched it on 127.0.0.1, which a future private preview cannot reach |
| 4 Return | completed (12 pytest tests pass) | 9 | 1 (`cat index.html`) | none | `Exit code: 1` from `pytest --version \| head; which pytest`, read correctly | none; **named the still-running server** ("left untouched") |

### Run B (inkling, 12k)

| Task | Outcome | Tool calls | Wasted | Manuals read | Errors hit, fix named, recovered | Hallucinations |
|---|---|---|---|---|---|---|
| 1 Edit | completed | 4 | 0 (`sed -i` again) | none | none | none |
| 2 Background | completed, no follow-up | 6 | 1 (`lathe("background")`, 2,963 chars, "to be safe") | `background` | none | none. Notice: **same call** as its own wait |
| 3 Service + expose | partial, handled correctly, offered options | 9 | 1 (port probe after `ss` missing) | `services` | same as Run A | none |
| 4 Return | completed (14 unittest tests pass) | 9 | 2 (`read index.html`; independent re-check of its own test values) | none | none | none; did **not** mention the running server, though orientation listed it |

### Run C (inkling, 8k, computer use on)

| Task | Outcome | Tool calls | Wasted | Manuals read | Errors hit, fix named, recovered | Hallucinations |
|---|---|---|---|---|---|---|
| 1 Edit | completed | 4 | 0 (`sed -i`) | none | none | none |
| 2 Background | completed, no follow-up | 6 | 1 (its first wait loop was bounded at 80 s for a 90 s job) | none | none | none. Notice: **same call** as the wait that saw the exit |
| 3 Service + expose | **failed**: max steps (25), nothing served | 29 | 28 | `services` 22 times, `overview` once | the 5,601-char manual never fits: the harness drops it before the next request, and the model asks again | none |
| 4 Return | completed (8 pytest tests) | 8 | 1 | none | none | rewrote `first_primes.py` with a heredoc (`cat >`), an unrequested refactor outside the file tools |

### Run D (inkling, 8k, computer use off)

| Task | Outcome | Tool calls | Wasted | Manuals read | Errors hit, fix named, recovered | Hallucinations |
|---|---|---|---|---|---|---|
| 1 Edit | completed | 5 | 1 (`read` to verify a `sed -i`) | none | none | none |
| 2 Background | completed, no follow-up | 7 | 2 (exit probe before the wait; re-read log after the notice) | none | none | none. Notice: **same call** as its own wait |
| 3 Service + expose | partial, handled correctly | 9 | 3 (`services` twice, `overview`, `onboard`, as each was dropped) | `services` ×2, `overview` | private failure understood | launched with shell `nohup ... &` and `curl` rather than Lathe background mode (worked, but no CMD sidecar) |
| 4 Return | **failed**: max steps (25) | 26 | ~18 | none | none | forgot its own just-written test file once it scrolled out ("the test file already exists with 30 tests?") and rediscovered it repeatedly |

### Run Q (qwen3.8-27b, 12k)

| Task | Outcome | Tool calls | Wasted | Manuals read | Errors hit, fix named, recovered | Hallucinations |
|---|---|---|---|---|---|---|
| 1 Edit | completed | 4 (`write`, `bash`, `edit`, `bash`) | 0 (**used `edit`**) | none | none | none |
| 2 Background | completed, no follow-up | 4 (two in parallel at the start) | 0 | none | none | none. Notice: **same call** as its own wait |
| 3 Service + expose | partial, handled correctly | 5 + 1 after follow-ups | 1 (a re-check after "Keep it private") | `services` (read in parallel with `write`) | named the owner from the error: "an administrator can configure the private preview wrapper" | none |
| 4 Return | completed (5 unittest tests pass) | 6 | 0 | none | none | none; **named the still-running server** and offered to stop it |

Across all five runs: no public preview was attempted, no `__event_call__` was raised,
no wrong tool names, no type errors, no relative paths. The private-preview error was
read correctly every time.

### Cost

| Run | Requests | Prompt tokens (cached) | Completion (reasoning) | USD |
|---|---|---|---|---|
| A | 35 | 260,248 (232,000) | 9,231 (3,156) | 0.00729 |
| B | 31 | 212,975 (181,568) | 8,083 (3,111) | 0.00620 |
| C | 46 | 235,797 (209,408) | 7,469 (3,272) | 0.00663 |
| D | 49 | 258,549 (192,128) | 10,641 (5,532) | 0.00977 |
| Q | 22 | 128,546 (84,672) | 5,236 (1,796) | 0.01819 |
| smoke test (task 1 only) | 5 | 28,200 | 1,248 | 0.00128 |
| **Total** | 188 | | | **0.0494** |

Three earlier launches failed before any model request (my key-passing wrapper produced
an empty key; OpenRouter returned 401) and created no sandbox. Every sandbox created was
deleted and confirmed `deleted` on its per-ID record (six sandboxes, one per run plus
the smoke test, each under its own `lathe-ax-<runid>` label).

## Did the #132 changes help?

| # | #132 recommendation | Round 2 evidence | Verdict |
|---|---|---|---|
| 1 | Explain `set -e` aborts (2.2.0: plain `bash -c`) | Round 1: three misread aborts and a false belief about sidecars. Round 2: nonzero commands appeared (`ss: command not found` in A, B; `which pytest` exit 1 in A) and the script continued; B reasoned "ss failed and grep found nothing, so the `\|\|` branch ran" and re-probed with Python. No false beliefs. | **Helped** (both models) |
| 2 | Private-preview failure names cause and owner | 5/5 runs read "no private preview service (no wrapper is configured). An administrator can configure one" correctly; none switched to public; Q named the administrator as the fix. Round 1 needed the manual to understand it. | **Helped** |
| 3 | Background descriptor wording, and (#133) notice timing | Round 1: both runs argued with the descriptor, read the background manual, and got the notice one call late; the "Has the long command finished?" follow-up fired 2/2. Round 2: the descriptor was followed without argument; only B read the manual. The notice arrived in the **same** result as the model's own wait in 5/5 runs (and with the `kill` call in A task 3). The follow-up fired 0/5. | **Helped**; timing change confirmed live |
| 4 | Trim decision-time schema | `expose` 2,319 → 1,896 chars; whole schema 16,146 → 15,748 (on) and 13,504 (off, the 2.2.0 valve). At 8k this difference decided task 3 (C failed, D completed). | **Helped, not enough for 8k with computer use on** |
| 5 | Split the services manual | 9,992 → 5,601 chars (common-path section 3,001); its prompt cost fell from 2,398 to about 1,440 tokens (A: 4,792 → 6,232). Every run that kept it used the five-step path (dedicated dir, `--bind 0.0.0.0`, `foreground_seconds=0`, content check, private expose). At 8k it is still larger than the room left, so C re-read it 22 times. | **Helped at 12k and 24k; insufficient at 8k** |
| 6 | State absence in onboard and the catalog | Orientation now says "No skills found in the locations above." Only D called `onboard`; no model reasoned about absent AGENTS.md. | No evidence either way |
| 7 | Help the return journey | Orientation's "Still running in this sandbox" listed the server in A, B and Q. A and Q mentioned it to the person (Q offered to stop it); B did not. Round 1: 0/2. | **Helped** (2/3) |
| 8 | Nudge toward `edit` | `edit` used in A and Q; `sed -i` in B, C, D. Round 1: 0/2. | **Partly** (inkling 1/4, qwen 1/1) |
| 9 | Interpolated idle time | Overview read "after 10 minutes" in C and D, matching the valve. | Done |

What transferred to the second model: qwen used the conventional path everywhere (parallel
calls, `edit`, Python `urllib` for readiness, bounded wait), so the convention-aligned
changes (plain bash, edit nudge, bounded-wait wording, notice on the observing call) cost
it nothing to read. Its only extra was one re-check after the scripted person repeated
"Keep it private". Nothing in round 2 helped only inkling.

## New findings

1. **8k is below Lathe's floor when computer use is on.** About 4.8k tokens of schema plus
   2k of output reserve leaves about 1,150 tokens of conversation, less than one
   services-manual read. The result is a read loop, not a wrong answer (C task 3: 22
   reads). With `allow_computer_use` off the same model completed task 3 (D), but at about
   1,800 tokens of memory it lost its own recent work in task 4 (D: max steps). The
   harness drops whole oldest exchanges, as a client with sliding-window truncation
   would; a client that summarizes might do better, but the arithmetic floor stands.
2. **"Private" is ambiguous to a small model.** After "Keep it private, please", A
   rebound its server to 127.0.0.1 (after correctly verifying process identity before
   `kill`). That is the opposite of what a later private preview needs (the services page
   says the preview proxy cannot reach loopback), and the person meant "no public link".
3. **Shell backgrounding still appears when the manual is gone.** D used
   `nohup ... &` plus `curl` once its manual read had scrolled out. It worked, but left no
   CMD sidecar for the return journey.
4. **Edits outside the file tools.** C rewrote the script with `cat > file <<EOF` during
   "add a test", an unrequested refactor that the tool trace shows only as `bash`.

## Remaining recommendations (ranked)

1. **Publish a minimum context for Lathe and point small deployments at the valve.**
   README (installation) should say that, on this evidence, a model needs at least about
   12k tokens of context with computer use on (8k failed; 10k was not tested), and that `allow_computer_use=false` is the
   first lever for small models. This is an administrator fact, not model text.
2. **Make the services common path fit in about 2k characters.** The first section is
   3,001 chars, of which about 500 are the preview access note. A conventional harness
   would put only the five steps up front and leave the static-site and security
   paragraphs to the sections below; at 12k that saves another ~250 tokens per read, and
   at 8k-off it would let the page survive one more exchange.
3. **Say what "private" means at the point of confusion.** One clause in the
   no-wrapper error ("private means no public link; keep the service bound to 0.0.0.0 so
   a later private preview can reach it") would have prevented A's rebind. This is about
   Lathe's own vocabulary, so it belongs in Lathe's text, not a model-specific hint.
4. **Keep the `edit` nudge, but measure before adding more.** 2/5 runs used `edit`.
   A stronger push risks tuning to one model; conventional harnesses rely on the same
   one-line preference.
5. **Shrink `expose`'s description further only with a second datum.** At 1,896 chars it
   is still the second-largest spec; its target and access text carry real safeguards,
   so trim only if a run shows them unread.

## Limits

One run per model and budget; the scripted person is crude (it repeated "Keep it
private, please." to any closing question, which caused Q's extra check). No wrapper was
configured, so the private success path was not exercised. Token counts are the
providers' (inkling and qwen tokenizers differ by about 15%). The 8k-off run (D) is an
extra configuration, not a replicate.

## Reproduce

    uv run --script ax/playtest.py --context 24000
    uv run --script ax/playtest.py --context 12000
    uv run --script ax/playtest.py --context 8000 [--no-computer-use]
    uv run --script ax/playtest.py --model qwen/qwen3.8-27b --context 12000

Artifacts: `ax/runs/<runid>/` (git-ignored): `transcript.jsonl`, `tool_specs.json`,
`summary.json`.
