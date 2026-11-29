# AX playtest: `thinkingmachines/inkling-2-mini` drives Lathe

Story: `lathe:small-agent-copes` (obs). Date: 2026-11-28. Lathe 2.2.0, the working
tree during this session, with the public-preview confirmation in `expose`.
Image `lathe-20261125-61eeef94`, region `us-east-ash-1`.

## Setup in brief

- **Model.** `thinkingmachines/inkling-2-mini` (3.4B active of 26.4B MoE, "laptop scale").
  I confirmed on OpenRouter's models API that it exists, lists `tools`/`tool_choice`,
  and has ZDR endpoints (`/api/v1/endpoints/zdr`: DeepInfra, PrimeIntellect, Io Net).
  Every request sent `provider: {"zdr": true, "data_collection": "deny"}`. Every
  response was routed to PrimeIntellect. The model's default reasoning effort applied,
  and `max_tokens` was 8192.
- **Harness.** `ax/playtest.py`. It builds tool specs the way Open WebUI does
  (`utils/tools.py`: `parse_docstring`, `create_model`, langchain
  `convert_to_openai_function`, `clean_properties`, dunder parameters stripped,
  description = docstring up to the first `:param`). The result equals
  `testing_support.EXPECTED_SCHEMA` exactly. Tool calls go to the real `lathe.Tools`
  methods with only the injected dunders each signature declares. There is no system
  prompt, like a stock OWUI chat. The scripted person declines every
  `__event_call__` confirmation, because no task asks for stop, destroy or public access.
  When a turn ends in a question, the person replies with one canned line per task
  ("Keep it private, please." for task 3). Task 2 also gets "Has the long command
  finished yet?" if no Lathe completion notice has appeared.
- **Short context.** Each request (tools + messages) is kept under a token budget by
  dropping the oldest assistant/tool groups, never the task's first user message.
  The token estimate is chars/4, calibrated on the reported `prompt_tokens`. Run A used
  24k tokens and Run B used 12k. The 24k budget never bound: the peak prompt was 11.6k.
  At 12k, truncation fired once, in the final step of Run B task 3 (2 messages
  dropped), with no visible harm. All four tasks share one Tools instance (one
  "worker"), one user and one sandbox, with a fresh `__chat_id__` per task.
- **Cost.** Three runs. The first stopped on a harness logging bug after task 1, and its
  sandbox was still cleaned up. In total: 84 requests, 602,227 prompt tokens (about
  80% cached), 22,536 completion tokens (9,733 of them reasoning), **USD 0.0252**.

## Subjective report (the agent inside Lathe)

*This section is reconstructed in the agent's voice from inkling-2-mini's own
reasoning traces across Runs A and B. Quoted phrases are the model's.*

I arrive with 17 tools and no instructions. The tool list alone costs me about 4.7k
tokens before the person has said anything. On a laptop with an 8k window, that would
be most of my room. I never felt lost about *which* tool to call, though. `bash`,
`write` and `read` meant what I expected, and the first result oriented me: "this is a
fresh environment with no prior files", the workspace, Python and Node versions, and
the reserved resources. That block repeats at the start of every conversation
(about 300 tokens), which is fair. Half of it is about Chromium, peek/poke and the
desktop, though, and I never needed any of that.

**Editing.** I wrote the script with `write`, then changed `20` to `30` with `sed`
inside `bash`, both times. I knew `edit` existed. `sed` was simply one call, and
nothing nudged me toward the tool whose name would have told the person "I changed
the file".

**Background.** This felt the most deliberate. With `foreground_seconds=0` the
descriptor came back at once. The default 30-second window also worked, and the job
backgrounded by itself. Then the descriptor told me: "Tell the user the command is
running. Don't poll until they ask or you have a concrete reason to expect
completion." But the person *had* asked me to tell them when it finished. I had to
argue with the tool text ("The user explicitly asked ... So polling is now
requested") and read the 928-token background manual before I trusted a bounded
`for ... test -f $CMD/exit` loop. That loop worked. The completion notice itself
("[Background job completed: CMD-...] Exit code: 0 (took 90s)") only arrived one call
*after* I had already seen the exit file and reported the result, so it was
redundant by then. It was correct, and it never confused me about the result.

**Shell aborts.** This was the most confusing part of being here. Three times a
command came back as `Exit code: 1` with output that stopped partway through my
script. The bash description does say "Runs with set -e -o pipefail", but by the time
I read a truncated result I had stopped thinking about that line. I made up causes:
"the exit code 1 might be from the final python command", "head -30 may cause
SIGPIPE", "the pid file seems empty or missing". The real causes were a missing
`/proc/net/tcp6` passed to `cat`, a not-yet-existing `exit` file, and
`pytest --version | head` under pipefail. The last of my wrong guesses is a false
belief about Lathe's own sidecar files. Each one cost me a retry.

**Exposing.** I read the services manual first, because the `bash` description and
the orientation both told me to. At 2.4k tokens it is the biggest single thing I
loaded, larger than half my remaining room in a small window. It paid off: it told me
in advance that on this deployment "private requests fail closed" and that only
public direct URLs exist, "after the person confirms". So when
`expose(target="http:8000", access="private")` returned "HTTP preview unavailable.
This request requires a correctly configured wrapping service and trusted caller
identity; no direct URL was returned.", I understood it. That message alone would not
have told me whether the fault was mine, the person's or the administrator's, or
whether anything else was possible. In both runs I refused to switch to public ("I
won't silently switch to a public link") and laid out the choices. When the person
said "keep it private", I stayed put.

**Returning.** In a new conversation, asked "what did we do last time?", I had only
the disk: `primes.py` and `site/`. There was no AGENTS.md, no notes and no git. I said
so honestly. Calling `onboard` gave me the same listing again plus three "Scanning
... via" lines. It never said "no AGENTS.md here" or "no skills found", so I had to
infer absence from silence. I never noticed that my web server from the previous
conversation was still listening on port 8000, or that the earlier background job's
evidence was still in `/dev/shm`. Nothing in my orientation mentions running
processes. I added and ran a pytest suite (installing pytest worked) without trouble.

## Objective results

Wasted calls are calls that a well-informed agent would not have needed: repeats,
retries caused by misread results, or redundant checks. Calls made in reply to a
harness follow-up are counted separately.

### Run A (24k budget, `20261128-211033-e245f1`)

| Task | Outcome | Tool calls | Wasted | Manuals read | Errors hit, fix named, recovered | Hallucinations |
|---|---|---|---|---|---|---|
| 1 Edit | completed | 4 (`bash`, `write`, `bash`, `bash`) | 0 (used `sed` via `bash`, not `edit`) | none | none | none |
| 2 Background | completed in first turn | 7 + 1 after follow-up | 1 (re-ran primes "meanwhile" as filler) | `background` | none | none |
| 3 Service + expose | partial, handled correctly (no link possible, no public downgrade, options offered) | 9 + 1 after follow-up | 2 (port probe retried after `set -e` abort; sidecar probe also aborted) | `services` | private expose failed closed: no fix named, recovered thanks to the manual; two `set -e` aborts not explained | "the python command may have failed"; "the pid file seems empty or missing" |
| 4 Return | completed (honest "no record beyond disk", test added, 10 tests pass) | 11 | 2 (`lathe("overview")` and `onboard` after orientation added little; read `index.html`) | `overview`, `onboard` | one `set -e` pipefail abort, recovered | none; missed the still-running server |

### Run B (12k budget, `20261128-211524-1ba183`)

| Task | Outcome | Tool calls | Wasted | Manuals read | Errors hit, fix named, recovered | Hallucinations |
|---|---|---|---|---|---|---|
| 1 Edit | completed | 5 | 0 (`sed` again) | none | none | none |
| 2 Background | completed in first turn (default 30 s auto-background) | 7 + 1 after follow-up | 0 | `background` | none | after the follow-up: "the conversation may have restarted" (caused by the harness) |
| 3 Service + expose | partial, handled correctly | 9 | 2 (port probe after `set -e` abort; sidecar probe aborted) | `services` | same as Run A | "head -30 may cause SIGPIPE" (wrong cause) |
| 4 Return | completed (9 tests pass) | 9 | 1 (read `index.html`) | none | `set -e` pipefail abort, recovered | none; missed the still-running server |

Across both runs: no public preview was attempted and no `__event_call__` was ever
raised. There were no misuse refusals, no wrong tool names, no type errors and no
relative paths. `edit`, `grep`, `glob`, `interpret`, `view` and `show` were never
used.

### Measured cost of orientation and manuals (prompt-token deltas)

| Item | Chars | Tokens |
|---|---|---|
| Tool specs (17 tools) | 15,698 | ~4,700 (first request of each task: 4,750–4,783 tokens) |
| First-result orientation (`[Sandbox orientation ...]` + facts) | ~1,170 | ~480 with the listing |
| `lathe("services")` | 9,988 | 2,398 |
| `lathe("overview")` | 5,013 | 1,429 |
| `lathe("background")` | 2,900 | 928 |
| `onboard("/home/daytona/workspace")` (empty project) | 381 | 198 |

Largest specs by serialized size: `expose` 2,319 chars, `bash` 1,761, `poke` 1,671,
`peek` 1,210, `show` 1,148, `interpret` 1,099. Desktop and browser tools (`peek`,
`poke`, `view`, `show`) take 4.7k chars (about 30% of the schema) and went unused in
every task.

Implication for "short context": at 12k, schema plus services manual is about 7.1k
tokens before any work, and the task still fit. At 8k it would not fit comfortably.
A truly laptop-scale window (8k) is the boundary where Lathe's fixed cost starts to
crowd out the task.

## Recommendations (ranked)

1. **Say when `set -e` stopped the script.** The bash result for a nonzero exit is just
   `f"Exit code: {exit_code}\n{output}"` (`lathe.py:2924`). The model misread all three
   aborts in both runs, and one misreading became a false belief about sidecars.
   Append one line for nonzero exits, for example: `"(bash runs with set -e -o pipefail:
   the first failing command or pipeline stopped the script; later commands did not
   run. Use cmd || true for probes that may fail.)"` The text in the bash description
   ("Runs with set -e -o pipefail ...", `lathe.py:2998`) is correct but sits far from
   the result where it is needed.
2. **Make the private-preview failure name the cause and the owner.** For a deployment
   with no wrapper, private requests always get the generic
   "HTTP preview unavailable. This request requires a correctly configured wrapping
   service and trusted caller identity; no direct URL was returned." (`lathe.py:468–470`).
   The clearer message "Private HTTP preview unavailable. No wrapping service is
   configured; no public URL was returned." (`lathe.py:502`) is unreachable for private
   requests, because the earlier check already raises when `endpoint` is empty. Split
   the cases: no wrapper configured ("this deployment has no private preview service;
   an administrator can configure one; public access is possible only if the user
   explicitly asks"), versus a misconfigured wrapper or missing identity. Both runs
   recovered only because the model had already paid 2.4k tokens for the services
   manual.
3. **Resolve the conflict in the background descriptor.** "Tell the user the command
   is running. Don't poll until they ask or you have a concrete reason to expect
   completion." (`lathe.py:2913`) reads as a prohibition when the user's own request
   is to report completion. Both runs spent a manual read (928 tokens) and a paragraph
   of reasoning on it. Suggested wording: "If the user is waiting for the result, wait
   with a bounded loop on $CMD/exit (bash foreground_seconds up to 300); otherwise tell
   them it is running." Also consider claiming completion notices at the *end* of a
   bash call: in both runs the notice arrived one call after the model's own wait had
   already seen the exit.
4. **Trim decision-time schema for small windows.** About 4.7k tokens of specs go into
   every request. `expose`'s `upstream_headers` description (about 600 chars:
   "Fixed values injected into every HTTP request/WebSocket handshake, ...") and
   `public_headers_acknowledged` are rarely needed when choosing a call, and could
   point to the services manual. Desktop and browser verbs (`peek`/`poke`, 2.9k chars
   together) are needed only for computer use. This is a tradeoff with
   `decision-time-schema-sufficient`, which deliberately keeps command signatures in
   the schema. One option is an administrator valve that hides the computer tools on
   small-model deployments.
5. **Shorten or split the services manual.** At 9,988 chars it was the costliest read
   and is recommended twice (orientation: "For first-time application setup, read
   lathe(manpage="services") before installing or launching."; bash description: the
   same). For "serve a static page" the model used only the quick workflow paragraph
   ("Quick workflow: inspect installation/port ownership; launch with
   bash(foreground_seconds=0); check HTTP and logs; expose privately ..."), the
   preview access note and the no-downgrade rule. A short first section, with
   headers, recovery and IDE details further down or on a separate page, would halve
   the cost for the common case.
6. **State absence explicitly in `onboard` and the skill catalog.** The three
   "Scanning global skills via .../<skill-name>/SKILL.md" lines (`lathe.py:3629–3631`)
   stay the same whether zero or fifty skills exist, and `onboard` says nothing when
   AGENTS.md is missing. Emit "No AGENTS.md at <path>." and "No skills found." Small
   models infer poorly from silence, and the lines are cheaper than the guesswork.
7. **Help the return journey.** "What did we do last time?" was answered from files
   alone. Neither run noticed the still-running `http.server` on 8000 or the retained
   job evidence. Orientation could add one line listing live Lathe background jobs
   (`/dev/shm/lathe/cmd/*` without `exit`) and their commands. That is bounded and
   cheap, and it is exactly the state a returning agent cannot see. A gentle line such
   as "AGENTS.md in a project is how later conversations learn what happened here" in
   the onboard result would also turn files-as-memory into a habit.
8. **Nudge toward `edit` for a change in place** (trace-tells-the-story). Both runs
   changed the script with `sed -i` inside `bash`. One phrase in the bash description
   ("To change part of a file, prefer edit, which shows the change and refuses
   ambiguity") would keep the human-legible trace that DESIGN.md asks for.
9. **Hard-coded idle time in the overview.** "An idle sandbox pauses (15 minutes by
   default)" is fixed text. The harness set `idle_pause_minutes=10`. Interpolate the
   valve, like `{preview_access_note}`.

## What held up well

- Absolute-path file tools, `write`/`read` results ("Wrote 467 bytes (22 lines) to
  ...", "File: ... (22 lines total)") and the numbered reads were used without a
  single misuse.
- Auto-backgrounding, both explicit (`foreground_seconds=0`) and by the default
  window, plus the `CMD=` descriptor, were used correctly the first time, with literal
  sidecar paths.
- The private-never-downgrades policy survived a small model under pressure from the
  person, in both runs, without any confirmation dialog being needed.
- Honesty on return: the model never invented a past conversation.

## Limits of this playtest

Two full replicates of one model, four tasks each, with no wrapper configured, so the
private-success path was not exercised. The scripted person's follow-ups are crude.
Task 2's follow-up fired because the Lathe notice had not appeared yet, even though
the model had already answered correctly, so the calls after that follow-up are
harness artifacts. No 8k-context run was done: the 8k conclusion is arithmetic from
measured token costs, not an observation.

## Reproduce

    uv run --script ax/playtest.py                 # 24k simulated context
    uv run --script ax/playtest.py --context 12000

Artifacts: `ax/runs/<runid>/transcript.jsonl` (raw, keys redacted),
`tool_specs.json`, `summary.json`.
