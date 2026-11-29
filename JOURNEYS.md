# Lathe journeys

*Internal design document, first pass 2026-11-28. Terms follow [LANGUAGE.md](LANGUAGE.md)
(proposed). Statuses are first readings of the code and tests, not an audit.*

A story map for design and testing. Its job is to tie Lathe's tests to what
administrators, users, link holders and agents need from a sandbox toolkit, so that
a rewrite of `lathe.py`, a new Daytona API or a new Open WebUI release would keep the
tests that matter and drop the ones that only pin today's implementation.

The method is borrowed from BayLeaf's platform map
([bayleaf/JOURNEYS.md](https://github.com/bayleaf-ucsc/bayleaf/blob/main/JOURNEYS.md)):
factions, literacy, terrain, a backbone, permanent story slugs, and rules for deriving
tests. Lathe does not nest under that map. Lathe is upstream software that BayLeaf is
one host of; BayLeaf's `chat:` and `sandbox:` maps should cite `lathe:` stories, not the
reverse. Where a Lathe story serves a BayLeaf platform need it says so, as an example
of a constellation, not as a dependency.

**Story identifiers.** Each story has a permanent semantic slug, cited as
`lathe:<slug>`. The slug names the need, never the persona, stage or tool. If a
story's meaning changes, strike it through with a pointer to its replacement and mint
a new slug; never reuse one.

**Status.** **ok** built and tested against this story; **?** built, untested (or only
documented); **gap** missing; **obs** a literacy or experience outcome that needs
observation of people or agents; **pin** tested only because it exists today.
Evidence in parentheses names tests in `test_unit.py` (bare names), `test_interpreter.py`
(`interp:`), the live suites (`integration`, `deployment`, `monitor`), or documents.

Disciplines in play: participatory design (personas, story maps), systems
administration and operations (installation, retention, upgrades), security
engineering (trust boundaries, credentials, previews), political economy (who pays for
compute and who decides about other people's data), software testing, and agent
experience (AX).

## 1. Place in the world

**The situation.** An Open WebUI administrator wants the models on their instance to
do real work: run code, keep files, serve a page, use a browser. The off-the-shelf
alternatives are vendor products (hosted code interpreters, vendor computer-use
agents) whose retention and terms the administrator does not set, or Open WebUI's own
code execution, which has no persistent per-user computer. Lathe offers each user one
persistent cloud sandbox on the administrator's Daytona account, reached through a
small, legible tool vocabulary.

That offer moves power and cost around, and the map should keep it visible:

- **The administrator pays and decides.** Compute, storage and paused memory cost the
  administrator's Daytona account. Retention of other people's forgotten files is the
  administrator's policy decision, made outside Lathe (DESIGN.md "State").
- **Daytona holds everything.** Files, processes and paused memory live with an
  upstream provider under its terms. `persistent` sandboxes are accepted but absent
  from Daytona's published schema (README "Lifecycle and retention").
- **The model acts with the user's credentials.** `env_vars` are entrusted to the
  agent; a public preview hands control to anyone with the URL; a desktop login is
  shared with every program in the sandbox. Lathe states these, it does not prevent
  them (README "Security and trust model").
- **Open WebUI stores what the person saw.** Shown images, HTML reports, screenshots
  and tool arguments live in chat history, under the instance's own retention.

**Constellations.** A deployment rarely stands alone. The systems around it change
which stories apply:

| Constellation | Example | Lathe creates? | Lathe deletes? | Previews | Neighbors in the sandbox |
|---|---|---|---|---|---|
| **Standalone** | chat.adamsmith.as | yes | yes, confirmed | own wrapper or direct URLs | none |
| **Hosted platform** | BayLeaf Chat | no: a provisioner does (`auto_create_sandbox=false`) | no: a dashboard does (`allow_sandbox_destroy=false`, key without `delete:sandboxes`) | the platform's gateway | managed apps, other surfaces' agents, the platform's retention job |
| **Restricted network** | an intranet with an egress allowlist | either | either | private only, intranet wrapper | intranet mirrors; `handbook_url` on the intranet |
| **Disposable** | the monitor, interactive trials, CI | yes | yes, by run label | test wrapper | none |

Several Open WebUI deployments may share one Daytona account (deployment labels), and
one deployment may run several workers (AGENTS.md "Multi-worker compatibility").

**Factions who come, and why** (mapped to BayLeaf's factions where one fits):

| Faction | Wants | Fears | Holds | BayLeaf faction |
|---|---|---|---|---|
| **Administrators** | a capable toolkit that installs in one step and does not surprise them | runaway cost, a breach through a public link, data they are responsible for but cannot see | the valves, the Daytona key, the choice to install or remove | Operator and contributors |
| **Constellation operators** | Lathe to fit their provisioning, deletion, preview and retention systems without forking | Lathe acting on lifecycle they own, drift between their docs and Lathe's | the provisioner, the wrapper, the retention job | Operator and contributors |
| **Users** | a computer the agent can use, results they can see and share | losing work, a leaked credential, surprise publication | their files, their consent at confirmations | Students, Instructors, Researchers, Staff |
| **Link holders** | to open what was shared with them | being tracked, a link that does more than it seems | almost none | Outsiders |
| **Reviewers** | claims they can check (isolation, credential boundaries, preview privacy) | claims that are only prose | approval, refusal | Campus governance |
| **Upstreams** (Open WebUI, Daytona, Cloudflare) | paying, well-behaved clients | abuse, load | APIs, terms, release cadence | Upstream providers |
| **Maintainers** | tests that catch real faults and survive rewrites | a bus factor of one, live suites that cost money | the repository, releases | Operator and contributors |
| **Peer administrators** | to copy Lathe or its patterns | adopting a one-person project | their own instances | Peer builders |
| **Agents** | legible tools, recoverable errors, orientation that fits a small context | ambiguity, silent failure, wasted tokens | the actions they take | Agents |

**Literacy it demands and teaches** (BayLeaf's dimensions):

| Dimension | Demands | Teaches, and where |
|---|---|---|
| L-use | little: ask in plain language | delegation to an agent that runs software, and watching it through tool names (DESIGN.md "Tools tell a human-facing story") |
| L-judge | some: a delivered tool result is not a correct one | failures are failures (`lathe:failure-never-looks-like-success`), `poke` delivery is not success (COMPUTER-USE.md) |
| L-data | rises at previews, secrets and screenshots | private vs. public previews, what chat history keeps (`lathe:stored-with-chat-said`), secrets are agent-visible |
| L-env | rises fast: AGENTS.md, skills, services, ports | onboarding, skill scopes, the services manual, consent to save skills |
| L-infra | administrators: high; users: little | pause vs. stop vs. delete, egress, who holds the data (Daytona), who pays |
| L-commons | none | weakly: shared skills (`~/.agents/skills`) that other agents can use |

**Borders Lathe owns or crosses.** Each is a test site: the explanation at the
crossing should be present, true and short.

- *Conversation vs. sandbox:* chats are stored by Open WebUI; files live in Daytona.
  Conversation namespaces organize; they are not a boundary against the owner.
- *Agent input vs. person display:* `view` vs. `show`.
- *Private vs. public:* every preview, and the desktop.
- *Running, paused, stopped, deleted:* what each keeps.
- *Lathe-owned vs. constellation-owned lifecycle:* creation, deletion, retention.
- *Open WebUI server vs. sandbox:* platform credentials, caller identity, deletion
  authority and preview policy stay on the server side.
- *Model-visible vs. secret:* administrator guidance and `env_vars` are model-visible.
- *Person vs. agent on the desktop:* handoff is a convention, not a lock.
- *Lathe vs. off-map:* the sandbox's network reach, decided by Daytona and the
  constellation.

## 2. People

| Persona | Faction | BayLeaf seed | Situation | What they need most |
|---|---|---|---|---|
| **Solo admin** | Administrators | Successor (as self) | runs one Open WebUI for themselves, a lab or a family; Docker, one Daytona key | install in minutes, sane defaults, deletion and cost under their control |
| **Platform operator** | Constellation operators | Successor | BayLeaf-like: a provisioner, a dashboard, a gateway, a reaper, several workers | Lathe to defer creation and deletion, use their wrapper, never wake or touch what it does not own |
| **Restricted admin** | Administrators | none fits | egress allowlist, intranet mirrors, no public previews | Lathe working without the public Internet, guidance pointing at intranet resources |
| **Evaluator** | Peer administrators, Reviewers | Peer builder, Reviewer | deciding whether to install | what it does to the instance, what it stores and where, what it costs, what can go wrong |
| **Tinkerer** | Users | First-year (later) | turns on the toolkit to see what an agent with a computer does | a first result with no setup, and no harm to anything they care about |
| **Builder** | Users | Grad builder, TA | runs a server, wants a collaborator to see it | a preview that exposes only what they intend, and the service still there tomorrow |
| **Analyst** | Users | Analyst | uploads an export, wants a chart and a cleaned file | Python state that persists, a chart in the chat, the file back out |
| **Clicker** | Users | TA, Staff | a web task that needs their login partway through | to log in without putting the password in chat, and to know what the agent can then reach |
| **Returner** | Users | Returning student | comes back after a week | the files there, and a true account of what was lost |
| **Link holder** | Link holders | none (Outsider) | got a preview URL in an email or a slide | to open it, and not be surprised by what it is |
| **Maintainer** | Maintainers | Successor | changing `lathe.py` | to know which tests protect a need and which only pin |
| **Agent** | Agents | Agent | a frontier model, or a small one with a short context | orientation that fits, tools that refuse misuse plainly, errors naming the fix |

## 3. Entrances, returns and exits

**Entrances.**
- *Administrator:* from the README or lathe.tools, deciding to install
  (`lathe:what-it-does-to-instance`); from a constellation that already provisions
  sandboxes (`lathe:provisioning-elsewhere`).
- *User:* the tool picker in a chat (Open WebUI's toggle, which Lathe does not
  control); a course or colleague who says "turn on the sandbox tool"; on BayLeaf, a
  Sandboxes user who wants Chat to see the same files.
- *Agent:* from nothing but the tool schema and the first tool result
  (`lathe:agent-orients-once`).
- *Link holder:* a URL, with no context.

**Returns.**
- A user returns to a paused or stopped sandbox (`lathe:return-after-absence`).
- An administrator returns for an upgrade (`lathe:upgrade-by-hand`) or when a retention
  job fails.
- An agent returns in a new conversation: files and skills persist, the interpreter
  does not.

**Exits.**
- A user takes files out (`lathe:files-out-before-deletion`) and moves to their own
  machine with the same AGENTS.md and skills (`lathe:skills-travel`).
- A user deletes the sandbox, or is told where deletion lives (`lathe:destroy-confirmed-and-complete`).
- An administrator removes Lathe (`lathe:uninstall-leaves-no-orphans`).
- Informed refusal: an Evaluator reads the trust model and declines.

## 4. Administrator backbone

`Evaluate → Install → Configure → Fit the constellation → Qualify → Operate → Upgrade → Retire`

### Evaluate
- **what-it-does-to-instance** ?: before installing, the admin learns what Lathe changes (registers tools, calls Daytona outbound, writes nothing into Open WebUI configuration) and what it injects into model context. (README "What it does to your instance"; no check that the claim matches behavior beyond `test_tools_interface`)
- **trust-model-before-install** ?: the admin can find where each kind of data lives (Daytona, chat history, the wrapper) and which risks are accepted rather than prevented. serves: journey:storage-stated-truly, journey:what-it-is-and-isnt. (README "Security and trust model", docs "Know where the work goes", SECURITY.md)
- **cost-before-install** gap: the admin can estimate what a user's sandbox costs running, paused and stopped, at the default shape, before turning it on for others. Defaults are stated (`cpu_cores`, `memory_gib`, `disk_max_gib`); their price and the cost of paused memory are not. serves: journey:cost-legible.
- **owui-floor-stated** ok: the minimum Open WebUI version is declared in frontmatter; compatibility is qualified against the admin's own host, not a version matrix. (frontmatter; `deployment`)

### Install
- **install-one-file** ok: one source file and its declared requirements install through the admin API or UI, with no sandbox-side package or public network needed for skill discovery. (`deployment` stages the exact local source; `monitor` installs into a fresh Open WebUI)
- **loads-as-owui-loads-it** ok: the toolkit loads and exposes the same typed schema whether or not Open WebUI's exec inherits future annotations. (`module` fixture, `import`/`owui-future-exec`; `test_tools_interface`, `test_loaded_wrapper_dispatches_typed_arguments`)
- **schema-is-the-contract** ok: the schema Open WebUI reads (names, defaults, types, descriptions) matches an independent specification shared by offline and deployed checks. (`testing_support.py`; `test_tools_interface`; `deployment`)
- **no-owui-storage-coupling** ok: Lathe imports nothing from Open WebUI and stores nothing in its file storage or configuration; loading, configuring and reading the manual work with every `open_webui` import blocked. (`test_loading_and_configuring_touch_neither_open_webui_nor_daytona`)

### Configure
- **valves-say-what-they-do** ?: each valve's description is enough to set it without reading code; secrets are password fields. (README "Valves"; no test of descriptions, deliberately: wording is not a contract)
- **creation-cannot-steal-identity** ok: `sandbox_create_overrides` cannot replace name, labels, persistence, idempotency key or volumes. (`test_create_overrides_cannot_replace_identity`, `test_create_request_carries_valves_and_protects_identity`)
- **refused-settings-reach-admin** ok: when Daytona refuses the configured shape, image or region, the refusal names the setting for the administrator rather than failing as a generic error. (`test_refused_settings_reach_the_administrator`)
- **guidance-reaches-agent-literally** ok: `onboarding_instructions` and `handbook_url` reach the agent once per conversation, labeled as administrator guidance, verbatim (no template expansion), and Lathe never fetches the handbook. (`test_installation_manual_guidance_is_literal_and_optional`, `test_first_image_queues_admin_guidance`)
- **image-built-and-rolled-back** ?: the admin builds the Lathe image, sets it, and rolls back by changing a valve; existing sandboxes keep theirs. (`image/build.py`; no test)
- **wrapper-or-direct-chosen** ok: with no wrapper, the admin knows every HTTP preview is a bearer URL; with one, private previews work and public ones use it. (`test_preview_configuration_and_direct_mode`; README "HTTP preview access")
- **computer-use-off-when-unfit** ok (since 2.2.0): an administrator whose sandboxes are too small for a desktop (it idles near 450 MB), or who does not want computer use, turns it off with `allow_computer_use`. `peek`, `poke`, `expose(target="vnc")` and the computer manual then refuse before any I/O, orientation and manuals stop mentioning them, and their descriptions shrink to one line on the next request without reinstalling, so the deployment stops paying context for tools it disallows. Open WebUI keeps the stored parameter schema until the source is reinstalled. serves: journey:cost-legible. (`test_computer_use_off_refuses_before_io_and_leaves_the_manuals`, `test_open_webui_request_path_shrinks_computer_descriptions_live`)

### Fit the constellation
- **provisioning-elsewhere** ok: with creation off, a user with no sandbox gets the operator's missing-sandbox message, and Lathe creates nothing. (`test_stale_discovery_never_selects_sandbox` with `sandbox_missing_message`; `test_standby_does_not_create_missing_sandbox`) serves: journey:offcampus-way-in (BayLeaf's chat:sandbox-setup-elsewhere).
- **deletion-elsewhere** ok: with deletion off, `destroy` is absent from the overview, and a call (from a schema Open WebUI stored earlier) returns the operator's directions without prompting or contacting Daytona, even if the valve changes during confirmation. (`test_disabled_destroy_refuses_direct_calls_and_updates_overview`, `test_destroy_refuses_when_disabled_during_confirmation`)
- **never-touch-what-it-does-not-own** ok: Lathe acts only on the sandbox the owner label authoritatively names; deleted ghosts in search, stale discovery and a sandbox replaced by a neighbor are never selected or stopped. (`test_stale_discovery_never_selects_sandbox`, `test_deleted_ghosts_in_search_do_not_make_association_ambiguous`, `test_stop_does_not_touch_reassociated_sandbox`, `test_deletion_in_progress_never_creates_replacement`)
- **deployments-share-account** ok: deployments sharing a Daytona account never select each other's sandboxes, even when the search index returns everything: the per-ID record's deployment label decides. (`test_shared_account_lookup_selects_only_this_owner_in_this_deployment`)
- **neighbors-share-sandbox** ok (live, 2026-11-28): other clients of the same sandbox (managed apps, another surface's agent) coexist with Lathe. A neighbor that talks to Daytona's toolbox directly keeps its processes and listener running through every Lathe tool, a pause and the wake; Lathe never adopts its processes or exposes its port beside a Lathe preview; its skill in the shared scope is discovered by `onboard` and first-call orientation without Lathe changing it; its files survive a stop. Once, with neighbor processes running, Daytona's record read `stopped` and then `stopping`; harmless, since the next tool call waits. serves: BayLeaf sandbox:chat-and-sandbox-agree. (`test_integration.py` neighbor phases; `test_skill_catalog_scopes_precedence_and_read_only_discovery`)
- **wrapper-plugs-in** ok: any wrapper conforming to `preview-wrapper/CONTRACT.md` works; identity comes from Open WebUI's injected user, never the model. (`test_preview_uses_trusted_identity_and_hides_credentials`; CONTRACT section 10; `deployment --preview-only`)
- **wrapper-fails-closed-when-misconfigured** ok: a wrapper with a missing or bad registration token or encryption key refuses every registration rather than accepting anyone or storing secrets in plaintext. (`preview-wrapper/test/index.test.js`)
- **wrapper-credentials-rotate-and-revoke** ok: an operator can rotate the registration token without breaking live previews, rotate the encryption key to end every lease at once, and revoke or replace one registration with immediate effect, leaving no old injected headers. (`preview-wrapper/test/index.test.js`)
- **many-workers-one-truth** ? (synthetic ok, live gap): with several Open WebUI workers, one interpreter identity per conversation, one completion report per job, and creation races converge. (`interp:test_interpreter_independent_workers_and_reloads`, `test_background_notice_survives_lost_poller_on_another_worker`, `test_concurrent_first_calls_converge_by_idempotency_key`; `integration` cross-worker phases; live multi-worker Open WebUI qualification open in #110)
- **retention-is-the-admins-job** ok (reference job): Lathe never deletes on its own, and ships `retention.py` for administrators to adapt: it lists sandboxes under the deployment label oldest first, is a dry run unless `--delete`, deletes only settled sandboxes with one unambiguous owner (rechecked just before deletion, capped per run), proves each deletion by the per-ID record, fails closed on incomplete listings and exits nonzero on any failure so a scheduler can alert. Warning owners stays open: see `lathe:warned-before-retention`. serves: journey:warned-before-loss (partly). (`test_retention.py`)
- **works-without-public-internet** ok (live, 2026-11-28): with all sandbox egress blocked (Daytona `network_policy.block_all`, verified on the sandbox's own policy record), write, edit, read, glob, grep, bash and interpret work from the Lathe image, a blocked download is an ordinary failed command rather than an error or a success, and the egress manual is readable. Intranet mirrors and an intranet handbook are not exercised. (`test_integration.py` "core tools work with all egress blocked"; `lathe(manpage="egress")`)

### Qualify
- **qualify-against-my-host** ok: the admin (or maintainer) can run model-mediated checks of local source against their own Open WebUI with a dedicated ordinary test user, never the production toolkit, and with files verified by a separate read rather than an echoed canary. (`deployment`)
- **fresh-install-monitored** ok: a fresh Docker Open WebUI with real inference and Daytona installs and uses Lathe end to end, leaving nothing behind. (`monitor`; `test_monitor.py`)
- **tests-leave-nothing** ok: live suites delete their sandboxes, toolkit and registrations on exit, including on failure; cleanup failure fails the run. (`integration`, `deployment`, `test_monitor.py`)

### Operate
- **one-sandbox-per-user** ok: concurrent first calls, deleted replays and foreign replays converge on one sandbox per owner; an ambiguous association refuses use and destruction. (`test_concurrent_first_calls_converge_by_idempotency_key`, `test_creation_walks_past_deleted_replays`, `test_creation_rejects_foreign_replay`, `test_duplicate_sandbox_association_refuses_use_and_destroy`)
- **users-cannot-reach-each-other** ok: identity comes only from Open WebUI's injected user, no tool takes an owner, and lookup selects only the sandbox whose authoritative record carries this owner's label, whatever the index claims. (`test_shared_account_lookup_selects_only_this_owner_in_this_deployment`, `test_stale_discovery_never_selects_sandbox`, `test_preview_uses_trusted_identity_and_hides_credentials`)
- **upstream-failure-legible** ok: Daytona failures (stuck boot, terminal states, toolbox errors) are bounded in time, named, and redacted, and a failed start never runs the tool. serves: journey:upstream-failure-legible. (`test_stuck_boot_is_bounded_and_reports_daytona_reason`, `test_lifecycle_terminal_failures_are_immediate`, `test_started_workspace_failure_never_runs_tool`, `test_computer_errors_pass_provider_message_bounded_and_redacted`)
- **credentials-stay-server-side** ok: the Daytona key, wrapper key and upstream bearer URLs never appear in tool results, errors or validation messages. (`test_preview_failures_are_closed_and_redacted`, `test_validation_never_renders_inputs_or_dictionary_key_locations`, `test_browser_script_errors_are_redacted`)
- **fleet-legible** gap: the admin can see which users have sandboxes, their state, size and last activity, without the Daytona console. Display names make the console readable (`test_create_request_uses_readable_display_name_without_changing_owner`); nothing more exists. serves: journey:cost-legible.

### Upgrade
- **upgrade-by-hand** ok (by decision): updates are manual; the installed version is readable by agents and admins. (`lathe(manpage="version")`; README "Updating"; SECURITY.md)
- **security-fix-reaches-admin** gap (by decision): Lathe has no notification channel; an admin learns of fixes only by watching releases. Record whether that stays a decision.
- **upgrade-keeps-sandboxes** ok: replacing the source (a fresh load, as Open WebUI does on upload) and changing valves contact no sandbox. (`test_loading_and_configuring_touch_neither_open_webui_nor_daytona`; BayLeaf's chat/evidence/lathe-upgrades.md records live reconciliation per upgrade)
- **stale-schema-tolerated** ok: a tool Open WebUI stored at install time but now disabled or changed refuses legibly. (`test_disabled_destroy_refuses_direct_calls_and_updates_overview`, `test_wrong_tool_errors_name_the_right_call`)

### Retire
- **uninstall-leaves-no-orphans** gap: removing the toolkit leaves sandboxes, previews and costs in Daytona; the README does not say so or say how to find them.
- **deployment-handed-on** ?: a successor can operate an existing deployment from the README, AGENTS.md and CI-MONITOR.md alone. serves: journey:platform-handed-on.

## 5. User backbone

`Turn on → Orient → Work → Run and watch → See results → Share → Step away and return → Take out and leave`

### Turn on
- **tradeoff-known-at-toggle** gap: when a user turns the toolkit on, they can learn what it trades: files stored with Daytona, secrets visible to the agent, previews possibly public. Lathe cannot draw on Open WebUI's toggle; the landing page and the agent carry it. serves: journey:toolkit-tradeoff-at-toggle.
- **first-call-just-works** ok: the first tool call creates or wakes the sandbox and runs, retrying readiness without a second creation. (`test_startup_readiness_retries_and_creates_workspace`, `test_started_tool_request_budget`; `integration`)
- **secrets-are-agent-visible** ?: a user setting `env_vars` is told the agent can read and disclose them. (README, landing page; the valve's own description is the only point of contact in the interface)

### Orient (the agent)
- **agent-orients-once** ok: the first sandbox-tool result in a conversation carries short orientation (sandbox facts, skill catalog, administrator guidance), once per worker, after an image result if the first is an image. (`test_chat_init_and_notice_delivery`, `test_auto_init_scans_default_workspace_skills`, `test_first_image_queues_admin_guidance`)
- **project-context-on-request** ok: `onboard(path)` gives a project's AGENTS.md and skills, with scope precedence and malformed neighbors tolerated, and says so when there is no AGENTS.md or no skill (small models infer poorly from silence). (`test_onboarding_merges_global_and_project_skills`, `test_skill_catalog_scopes_precedence_and_read_only_discovery`, `test_skill_catalog_real_yaml_and_malformed_neighbors`, `test_onboarding_states_absent_instructions_and_skills`)
- **manual-on-demand** ok: task-specific manual pages exist, so orientation stays short; every page is listed in the overview, the page index and the lathe tool description. (`test_rendered_manual`, `test_every_manual_page_is_discoverable`)
- **misuse-refused-with-the-fix** ok: wrong types, relative paths, wrong tools and bad desktop arguments are refused before any I/O, naming the parameter and the right call, never echoing values. (`test_bad_types_rejected_before_io`, `test_relative_file_path_never_reaches_http`, `test_wrong_tool_errors_name_the_right_call`, `test_argument_errors_teach_the_command_signature`, `test_computer_rejects_misuse_before_io`)
- **decision-time-schema-sufficient** ok: the tool schema alone (before any manual is read) carries the command signatures a model needs to choose and call a desktop or browser verb correctly. Rarely needed detail (expose's upstream_headers) is cut to a pointer at a manual that must exist (#133). (`test_decision_time_descriptions_carry_browser_signatures`, `test_manuals_named_in_tool_descriptions_exist`)
- **small-agent-copes** obs (first evidence 2026-11-28): a small model with a short context completes the core journeys (edit, run, background, expose) from orientation and manuals alone. First playtest: inkling-2-mini (3.4B active) at 24k and 12k budgets completed edit, background and return, and handled a fail-closed private preview without switching to public; it lost calls and formed false beliefs where bash results do not say `set -e` stopped a script, where the private-preview error hides its cause, and where the background descriptor discourages waiting the user asked for. The fixed tool schema costs about 4.7k tokens per request. Round 2 (#133): with plain bash, the named private-preview cause, the split services manual and notices on the observing call, inkling at 24k and 12k and qwen3.8-27b at 12k completed every core journey without false beliefs, and the notice arrived with the agent's own wait in all five runs; at 8k inkling failed task 3 with computer use on (the services manual never fits beside the schema) and lost its own work in task 4 with it off. serves: journey:agent-self-onboards-from-docs. (`ax/REPORT-inkling-2-mini.md`, `ax/REPORT-round2.md`, `ax/playtest.py`; recommendations in #132, #133)

### Work
- **files-round-trip-exactly** ok: what is written reads back exactly, line ranges mean what they say, and newline conventions survive bounded reads. (`test_write_roundtrip`, `test_read_ranges`, `test_bounded_read_preserves_universal_newlines`, `test_file_core_http_roundtrip`)
- **search-uses-standard-grammar** ok: `glob` and `grep` use ripgrep's own glob and regex grammar (braces, `!`, ignore rules), relative to the workspace, so what an agent already knows works and a bad pattern reports ripgrep's error. (`test_rg_globs_use_standard_braces_and_relative_scope`, `test_rg_regex_errors_binary_and_large_output`, `test_search_core_executes_quoted_arguments_and_clamps`)
- **edits-unambiguous** ok: an edit changes exactly one match, or fails without writing. (`test_edit_is_unambiguous_or_non_destructive`)
- **reads-and-searches-bounded** ok: reads, greps and globs return bounded, labeled output with a way to get the rest. (`test_read_limit_and_missing_file`, `test_read_oversized_line_has_explicit_byte_preview`, `test_rg_search_bounds_and_concrete_evidence`, `test_output_tail_is_bounded_and_recoverable`)
- **failure-never-looks-like-success** ok: a failed write, a killed or signaled script, or truncated toolbox output reports failure, never empty success. (`test_failed_write_does_not_emit_success`, `test_killed_script_is_a_failure_not_empty_success`, `test_signaled_bash_reports_failure_even_with_output`, `test_truncated_tool_output_fails_closed`)
- **commands-run-as-written** ok (since 2.2.0): a `bash` call behaves like a plain `bash -c`, as in the harnesses agents are trained in: no hidden `set -e` or `pipefail`, later commands run after a failure, the exit status is the last command's, and an agent that wants strict mode opts in. Lathe's own preamble still fails closed. Found by the small-model playtest, where silent `set -e` aborts produced invented causes even with signposting (#132). (`test_bash_script_runs_like_plain_bash_and_preserves_environment`, which uses real bash as the oracle)
- **trace-tells-the-story** obs: a person following the conversation can say what the agent did from tool names and results alone. (DESIGN.md; INTERACTIVE-TRIAL.md is the instrument)

### Run and watch
- **long-work-backgrounds** ok: a command outlasting the foreground timeout becomes a background job with logs, and its completion is reported exactly once, with a true duration, to a later tool result in the same conversation, even across workers or a dead watcher. A bash call that sees a job finish (often the agent's own wait on it) returns the notice itself, as it ends (#133). (`test_background_bash_poll_delivers_once`, `test_wait_that_sees_a_job_finish_returns_its_notice`, `test_command_whose_watcher_died_still_reports_once`, `test_notice_duration_uses_sandbox_start_and_end`, `test_background_notice_survives_lost_poller_on_another_worker`; `integration`)
- **nothing-runs-while-away-said** ?: the user knows a paused sandbox does nothing and that no notice wakes an idle conversation. serves: journey:reception-separate-from-action. (README, DESIGN.md; not said to the user in the interface)
- **python-state-persists** ok: interpreter state persists within a conversation, across pauses and reloads, and is separate per conversation. (`interp:test_interpreter_namespaces`, `interp:test_interpreter_independent_workers_and_reloads`; `integration`)
- **sandbox-side-records-bounded** ok: the logs, exit evidence and interpreter records Lathe keeps inside the sandbox are bounded in count and age, so the sandbox does not silently accumulate a history of the user's work. serves: journey:storage-stated-truly. (`test_completed_bash_retention_is_bounded`, `interp:test_interpreter_abrupt_python_exit_and_result_retention`; the bounds are stated in the background and interpret manuals, not to the person)
- **uncertain-run-never-replayed** ok: a submission whose outcome is unknown is never run twice. (`test_interpret_ambiguous_response_never_replays`, `interp:test_interpreter_lost_response_idempotency`, `interp:test_interpreter_unpublished_run_blocks_and_completed_run_reconciles`)

### See results
- **agent-sees-the-image** ok: `view` delivers the exact image bytes to a vision model in Open WebUI's image convention, and refuses a known text-only model before reading. (`test_view_content_detection`, `test_text_model_view_refused_before_io`, `test_computer_screenshot_byte_exact`; `deployment` view)
- **person-sees-without-agent** ok: `show` puts images or an HTML report in front of the person without adding them to the agent's input, all or nothing per batch. (`test_show_delivers_only_to_ui`, `test_show_batch_failure_does_not_publish`)
- **shown-report-has-no-way-out** ok except self-navigation (gap, #131): a shown HTML report runs in an opaque-origin frame that cannot fetch, load subresources, submit forms, open windows, navigate the parent or top page, or read Open WebUI's storage, cookies or page, under Open WebUI's default, same-origin and maximal embed settings, in Chromium and WebKit; its scripts still run. One channel remains: the frame can navigate itself, sending data in the URL and loading a remote page into the embed without Lathe's CSP. Messages it posts to the parent arrive with origin `null`, not from the embed window Open WebUI trusts. (`test_browser.py`, with negative controls showing CSP removal and a same-origin frame both leak; `test_show_html_runs_isolated_outside_model_result`; Firefox not run locally)
- **stored-with-chat-said** ?: the person knows shown content and screenshots are kept with the conversation. (landing page; README)

### Share
- **private-means-owner-only** ok (Lathe and wrapper), ? (real browser): a private preview is reachable only by the owner after the wrapper's sign-in, never downgrades, and fails closed. The wrapper's Node tests establish cookie attributes (`__Host-`, Secure, HttpOnly, SameSite=Lax, no Domain), stripping of session cookies both ways, PKCE, single-use host-bound OIDC state, owner matching and session expiry with the registration. Still needs a real browser: host-only cookie storage, browser enforcement of `__Host-`, SameSite on the identity provider's redirect, cookies on browser WebSocket handshakes; the demo is partial evidence. No test asserts that a host-mismatched callback never reaches the token endpoint. (`test_header_requests_cannot_silently_downgrade`, `test_preview_failures_are_closed_and_redacted`; `preview-wrapper/test/*.test.js`; `demo-uses-real-private-auth`)
- **public-is-explicit** ok: every exposure names its access; public falls back to a direct URL only when headerless; header injection requires the wrapper's acknowledgement. (`test_public_preview_falls_back_to_direct_url`, `test_public_injection_requires_acknowledgement_before_io`, `test_removed_or_invalid_expose_targets_fail_before_io`)
- **public-consequence-told-to-person** ok (since 2.2.0): before a public preview is published, Lathe asks the person (not the agent) to confirm, in a dialog saying anyone with the URL can use the service or desktop, for how long, and which injected headers every visitor will act with (names only); declining publishes nothing, a dead service is never offered, and an interface that cannot ask refuses before any I/O. Changes BayLeaf's documented accepted risk. serves: journey:public-link-least-power. (`test_public_preview_asks_the_person_before_publishing`, `test_public_preview_without_a_way_to_ask_is_refused_before_io`, `test_unreachable_service_never_mints_a_preview`)
- **upstream-headers-for-apps** ok: a Builder whose app needs fixed headers (an API version, a host check) gets them injected by the wrapper for that registration only; bounds are enforced before I/O, values are never echoed, and an unacknowledged injection fails closed with no direct fallback. (`test_preview_headers_are_registration_scoped_and_not_echoed`, `test_upstream_header_bounds_are_inclusive`, `test_header_requests_require_wrapper_before_signing`, `test_acknowledgement_needed_only_for_public_injection`, `test_invalid_upstream_headers_rejected_before_io`; CONTRACT section 4)
- **dead-service-not-shared** ok: a preview is never minted for a port nothing listens on. (`test_unreachable_service_never_mints_a_preview`, `test_listener_classification`)
- **lifetime-legible** ?: the person can tell how long a preview lasts and that it does not keep the service or sandbox alive. (tool result reports wrapper expiry separately; README "Lifetime and browser behavior"; no test of the wording, by policy)
- **lease-enforced** ok: a preview stops working at its stated expiry even if storage lags behind, and no sign-in or session outlives the registration it was granted for. (`preview-wrapper/test/*.test.js`: absolute expiry, ciphertext tampering, workerd KV expiry)
- **apps-work-behind-wrapper** ok: an app behind a preview receives the browser's own headers, Origin, Basic auth, Fetch Metadata, cookies, bodies, redirects, error bodies and WebSocket frames unchanged, so it behaves as if reached directly. (`preview-wrapper/test/*.test.js`: CONTRACT cases F, D, E, HTTP and WebSocket runtime)
- **link-holder-knows-terms** gap: someone opening a preview learns whose sandbox it is and that it is temporary. The reference wrapper's default hostname says only private or public; an operator template can add hints, but hostname text is not a reliable statement of terms (`preview-wrapper` test "hostname text never determines access policy"); no page names the owner or the expiry, and public previews show no page at all. BayLeaf's hostnames carry the owner and access. serves: journey:outsiders-know-terms.

### Use the desktop
- **login-without-password-in-chat** ok: the agent can bring a page to a login, hand off, and resume from a fresh observation; challenge pages carry the handoff. (`test_challenge_notice_detects_cloudflare_and_carries_handoff`, `test_live_view_offer_follows_first_page_poke_once_per_chat`; `integration` page phases)
- **looking-never-acts** ok: `peek` never starts the desktop or sends input; `poke` starts it when needed. (`test_peek_never_starts_or_touches_a_down_display`, `test_poke_starts_down_desktop_before_acting`)
- **input-refuses-ambiguity** ok: clicks and typing refuse ambiguous, covered or non-editable targets before any input. (`test_page_click_refuses_ambiguity_before_scroll_or_input`, `test_page_click_refuses_covered_target_before_input`, `test_page_type_rejects_non_editable_targets_before_input`; `integration`)
- **person-sees-the-desktop** ok: the person is offered the live desktop once per conversation, through the ordinary preview policy; exposing it never starts the desktop and private never downgrades. (`test_vnc_preview_uses_existing_policy_and_landing_path`, `test_vnc_does_not_start_desktop_or_downgrade_private`, `test_live_view_offer_follows_first_page_poke_once_per_chat`)
- **web-results-saved-whole** ok: a page or document the agent found on the web is saved into the sandbox as the served bytes (a PDF as the PDF, not a print of the viewer), streamed and stopped at a size limit. (`test_page_save_mode_selection`, `test_page_save_fetch_streams_and_stops_at_limit`; `integration` page phases)
- **login-reach-said** ?: the person knows a login on the desktop is usable by everything in the sandbox. (README; COMPUTER-USE.md; not said at handoff by a test)

### Step away and return
- **pause-and-stop-on-demand** ok: the user can pause (keep everything) or stop with confirmation (lose processes and memory), through the control plane even if the shell is broken; cancelling keeps the sandbox. (`test_sandbox_standby_uses_only_control_plane`, `test_stop_requires_confirmation_and_keeps_sandbox_when_cancelled`, `test_stop_joins_concurrent_resume`)
- **return-after-absence** ok: any later tool call wakes a paused or stopped sandbox, once, without a duplicate start from another worker. After a wake, Lathe waits for three consecutive authenticated toolbox probes, because Daytona's proxy can refuse requests for seconds after first accepting one (#134); a refusal that still reaches a tool says the request did not run and is safe to retry. (`test_wake_waits_out_proxy_auth_flapping`, `test_proxy_refusal_says_nothing_ran_and_retry_is_safe`, `test_lifecycle_ready_and_restartable_states`, `test_lifecycle_transition_restarts_once_after_terminal_state`, `test_lifecycle_resume_lost_to_another_worker_is_not_an_error`; `integration` restart phase)
- **still-running-shown-on-return** ok (since 2.2.0): a new conversation's orientation lists what earlier work left running: live Lathe background jobs with their command, and listening ports with scope and owner (provider daemons omitted), bounded, or says nothing is running; stale jobs from before a stop are not listed. A returning agent neither restarts a running server nor forgets it. Found by the small-model playtest (#132). (`test_orientation_lists_what_is_still_running`; live listing of a neighbor's port not yet exercised)
- **told-what-was-lost** ok: after a stop, the agent learns interpreter memory is gone and files are kept, and desktop input after a restart is warned. (`interp:test_interpreter_process_loss_warns_and_preserves_files`, `test_stop_warns_about_input_after_restart`; `integration`)
- **states-named-alike** gap: Lathe, its manuals and its constellations name sandbox states the same way. The landing page and the model-facing text do (aligned 2026-11-28, Lathe 2.1.2); the README and BayLeaf's docs do not yet. See LANGUAGE.md and Upward. serves: journey:borders-named-consistently.

### Take out and leave
- **files-out-before-deletion** ?: a user can get their files out (a file browser through a private preview, a git remote). No whole-sandbox export. serves: journey:take-everything-out. (egress manual; `handbook/dufs.md`)
- **destroy-confirmed-and-complete** ok: deletion needs the user's confirmation and reports success only when Daytona's per-ID record says deleted. (`test_destroy_requires_consent_and_authoritative_completion`)
- **warned-before-retention** gap: before an administrator's retention job deletes a sandbox, its owner is warned. Lathe has no outbound channel and no hook. serves: journey:warned-before-loss.
- **skills-travel** ?: skills and AGENTS.md saved in the sandbox work for agents elsewhere (desktop, other surfaces) because shared skills must not assume `expose` or Open WebUI. serves: journey:steer-with-agents-md, journey:shared-skill-works-unchanged. (DESIGN.md "Skills grown with consent"; no test)
- **skills-saved-with-consent** obs: a successful procedure becomes a skill only when the user asks or approves, and existing skills are never overwritten. (DESIGN.md; handbook "Offer a skill after success"; INTERACTIVE-TRIAL.md)

## 6. Reviewer and maintainer stories

- **namespaces-not-security-said** ?: a Reviewer finds stated that conversation separation organizes work but is not a boundary against the owner or their agents. (AGENTS.md; INTERPRETER-STATE.md)
- **preview-claims-checkable** ok: the preview protocol has a conformance kit that a third party can run against any wrapper, with proof the kit detects faults. serves: journey:claims-independently-verifiable. (CONTRACT section 10)
- **tests-detect-injected-faults** ok: replacement coverage is shown to catch plausible faults. (`interp:test_interpreter_contracts_detect_injected_faults`; CONTRACT 10.3)
- **live-runs-isolated** ok: live and disposable runs touch only identities, toolkits and sandboxes they own (exact run labels, a restricted non-admin completion account, access revoked before replacement, loopback-only listeners), and ignore other traffic on shared sockets. (`test_monitor.py`, `test_demo_local.py`)
- **evidence-sanitized** ok: published evidence (monitor artifacts, socket traces, demo captures) carries no credential, and events are filtered by chat and message before anything is retained. (`test_artifacts_redact_credentials`, `test_socket_filters_before_retaining_printing_tracing_or_completing`, `test_capture_environment_does_not_inherit_hosted_targets_or_server_keys`)
- **inference-policy-held** ok: paid model runs enforce the provider privacy policy, the selected model and a budget before any request reaches the upstream, and record which model actually served. (`test_relay_rejects_lost_policy_before_upstream`, `test_relay_forwards_real_body_and_records_concrete_model`, `test_live_relay_rejects_privacy_or_budget_drift_before_upstream`)
- **qualification-needs-independent-evidence** ok: a run counts as qualifying only on evidence gathered independently of the model's claims and Lathe's own output (a separate read, an independent download), and the oracle rejects plausible false successes. (`test_journey_oracle_rejects_plausible_false_success`, `test_publication_qualification_requires_independent_evidence`, `test_independent_downloads_verify_policy_and_final_artifacts`)
- **demo-uses-real-private-auth** ok: the recorded demo signs in through the real wrapper's private authentication (PKCE, host-bound callbacks) against a local identity fixture over loopback TLS, so the demo is also browser-side evidence for `lathe:private-means-owner-only`, though nondeterministic and not a qualification. (`test_identity_code_exchange_and_verified_user`, `test_identity_rejects_unbound_callbacks`, `test_infrastructure_uses_real_worker_private_auth_and_loopback_tls`)
- **story-cited-tests** ok: every collected test names the stories it protects with `@pytest.mark.story(...)`, or is labeled `pin` or `implementation`; collection fails on a missing marker, an unknown slug, or a dangling citation in this file. (`conftest.py`)

## 7. Cross-surface journeys

**Standalone, first afternoon.** A Solo admin installs from the README
(`install-one-file`), sets the Daytona key and deployment label, leaves creation and
deletion on, and skips the wrapper. A Tinkerer in their instance asks for a chart
(`first-call-just-works`, `python-state-persists`, `person-sees-without-agent`), then
asks to "show it to my friend": with no wrapper, the agent must choose public, and the
direct URL is a bearer link (`public-is-explicit`). The gap is
`public-consequence-told-to-person`: the friend's link is also everyone's.

**BayLeaf Chat and Sandboxes.** A Platform operator runs Lathe with creation and
deletion off (`provisioning-elsewhere`, `deletion-elsewhere`), BayLeaf's gateway as
wrapper (`wrapper-plugs-in`), several workers (`many-workers-one-truth`) and BayLeaf's
reaper (`retention-is-the-admins-job`). A Chat crosser uses Code Sandbox, then opens
OpenCode Web on Sandboxes over the same files (`neighbors-share-sandbox`). The
handoff owes them: conversations are separate, files are shared, the sandbox's states
mean the same on both surfaces (`states-named-alike`).

**Restricted network.** A Restricted admin points `handbook_url` at an intranet copy
and writes administrator guidance naming the mirrors. An Analyst's agent fails to
download a package, reads the egress manual and asks the user to upload it through a
file browser (`works-without-public-internet`). Untested end to end.

**The link holder.** A Builder exposes a demo privately for themselves, then publicly
for a class. A student opens it on a phone: what tells them whose machine this is
and that it will vanish tomorrow? (`link-holder-knows-terms`, `lifetime-legible`)

## 8. Test alignment

**Tiers to stories.** Each tier qualifies a different border:

| Tier | Border it qualifies | Stories it carries |
|---|---|---|
| offline (`test_unit.py`, `test_interpreter.py`) | Lathe's own contracts with fakes for Daytona, Open WebUI and the wrapper | most **ok** stories above |
| offline browser (`test_browser.py`, Playwright; Chromium and WebKit, Firefox when installed) | a shown report inside an imitation of Open WebUI's embed, under its default, same-origin and maximal sandbox settings | shown-report-has-no-way-out (with the self-navigation leak as a strict xfail, #131) |
| offline retention (`test_retention.py`) | the reference retention job against a lagging fake index | retention-is-the-admins-job |
| wrapper (`preview-wrapper/test/*.test.js`, Node and Miniflare) | the reference wrapper to the protocol | private-means-owner-only (wrapper half), lease-enforced, apps-work-behind-wrapper, wrapper-fails-closed-when-misconfigured, wrapper-credentials-rotate-and-revoke, upstream-headers-for-apps, preview-claims-checkable |
| integration | Lathe to live Daytona | first-call-just-works, long-work-backgrounds, python-state-persists, return-after-absence, told-what-was-lost, input-refuses-ambiguity, neighbors-share-sandbox, works-without-public-internet, many-workers-one-truth (independent Tools instances) |
| deployment | Lathe inside a live Open WebUI with a real model | install-one-file, schema-is-the-contract, qualify-against-my-host, agent-sees-the-image, wrapper-plugs-in (`--preview-only`) |
| monitor | a fresh installation with real providers | fresh-install-monitored, tests-leave-nothing |
| AX playtest (`ax/playtest.py`) | Lathe's shipped tool text in front of a small model | small-agent-copes (obs instrument; report per model) |
| interactive trial | a person in the loop | trace-tells-the-story, skills-saved-with-consent (obs instruments) |

**Citation convention (enforced).** Every collected Python test carries
`@pytest.mark.story("slug", ...)`; `pin` (exists only because today's implementation
does) and `implementation` (internal, no user-facing need) are reserved. Every
`test(` call in the wrapper's Node tests has a `// lathe:<slug>, lathe:<slug>` line
directly above it. `conftest.py` fails collection, before any test runs, on a missing
marker or citation line, an unknown slug, a slug defined twice here, or a `lathe:`
citation (in root Markdown, Python tests or the wrapper's Node tests) that this file
does not define. The live suites have no pytest tests; their module docstrings and
phase comments cite the stories they carry. A new test therefore starts by naming its
need, and a test that cannot name one is either a pin or a sign a story is missing.

**Coverage, computed.** To list stories no test cites, compare the slugs defined here
with the citations (`grep -oh 'mark.story([^)]*)' test_*.py` and
`grep -oh 'lathe:[a-z0-9-]*' preview-wrapper/test/*.js`). Every **ok** story has a
citing test except `owui-floor-stated` (declared, qualified only by running the
deployment suite against a host), `upgrade-by-hand` (a decision) and
`story-cited-tests` (enforced by `conftest.py` itself). A **?** story with citations
has partial evidence, named in the story: `many-workers-one-truth` (synthetic workers
only) and `secrets-are-agent-visible` (the injection is tested; telling the person is
not).

**What the 2026-11-28 alignment pass found.** Writing tests for untested stories
found more than missing coverage:

- A real leak: a shown report can send data by navigating its own frame (#131). The
  "no network" claim was prose; the browser test made it a measurement.
- A real bug: the clear "no wrapping service is configured" message can never be
  shown for private previews, because a generic check fires first (#132, from the
  small-model playtest).
- A release hazard: Lathe 2.1.2's wording pass broke two exact-string checks in the
  live integration suite (a cold-boot retry and the interpreter-busy check), which
  the offline suite could not see. Live suites now match the stable `Error:` prefix
  plus a phrase; when changing tool text, grep the live suites too.
- Three needs the map lacked, found by tagging the wrapper's tests, and a design
  decision (public previews now need the person's confirmation, 2.2.0).

**Where the next tests should go**, ordered by risk:

1. `shown-report-has-no-way-out`: decide #131 (static by default, or detect and blank), then flip the xfail.
2. `warned-before-retention`: owners are still not warned before retention deletes their work; Lathe has no outbound channel.
3. `private-means-owner-only`, real-browser half: host-only cookie storage, browser `__Host-` enforcement, SameSite on the identity provider's redirect, cookies on browser WebSocket handshakes; and a test that a host-mismatched callback never reaches the token endpoint.
4. `link-holder-knows-terms`: nothing tells a link holder whose sandbox a preview is or when it ends.
5. `small-agent-copes`: rerun the playtest on 2.2.0 at 24k, 12k and 8k budgets with a second model (#133).

## 9. Upward (findings for constellations, first for BayLeaf)

- BayLeaf `chat/DESIGN.md` "Code Sandbox (Lathe)" names version 2.0.0, a tool list
  without `show`, `peek`, `poke`, `pause` or `stop`, and valves Lathe no longer has
  (`auto_stop_minutes`, `auto_archive_minutes`, `auto_delete_minutes`); Lathe 2.1.1 has
  `idle_pause_minutes` and `max_run_minutes`. serves: journey:docs-match-behavior.
- BayLeaf `LANGUAGE.md` says the 24-hour run cap leads to **stopped**; Lathe's README
  says `max_run_minutes` **pauses**. One of them is wrong for BayLeaf's configuration;
  check against Daytona before either changes.
- BayLeaf `chat:sandbox-keeps-files` cites "upstream Lathe tests not in this repo";
  it can now cite `lathe:return-after-absence` and `lathe:told-what-was-lost`.
- BayLeaf's `scripts/check_journeys.py` resolves prefixes to paths in its own repo;
  citing `lathe:` needs an external map or a vendored copy of this file's slugs.
- Fixed in Lathe, 2026-11-28 (listed because constellations copy these words): the
  landing page said "Automatic sandbox deletion is disabled by default, but an admin
  can change that policy", which read as a Lathe valve (there is none; deletion is an
  external job); the README said Lathe registers fourteen tools (it registers
  seventeen). Lathe 2.1.2 aligns the model-facing text (tool descriptions,
  manuals, notices, confirmations) with LANGUAGE.md; constellations that quote
  Lathe's notices (such as "Sandbox was restarted") should follow.

## 10. Open questions

- Should Lathe tell the *person*, not only the agent, at the riskiest crossings
  (public preview, secrets, desktop login)? Lathe's only channel to the person is
  confirmation dialogs and what the agent says; a confirmation for public previews
  would change the accepted-risk decision BayLeaf documented.
- Is `retention-is-the-admins-job` a gap Lathe should close (a reference job in the
  repo) or a sufficiency decision to record?
- Which faction does Lathe under-serve on purpose? Link holders have almost no
  leverage and no account; the map should say whether that is accepted.
- Should the user backbone split by constellation (BayLeaf users never see creation),
  or stay one backbone with constellation-specific statuses?
