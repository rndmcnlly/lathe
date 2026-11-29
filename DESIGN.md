# Lathe: a legible sandbox interface

## Tools tell a human-facing story

Tool calls are part of the user interface, not only an API for the model.
As `glob`, `read`, `grep`, `edit`, `bash`, and `view` scroll past, their names
tell the person following the work what the agent is doing: discovering,
inspecting, searching, changing, executing, and checking the result.

Collapsing those operations into `bash` would reduce the tool vocabulary but
hide that story inside shell commands. Preserve useful, recognizable operations
even when their implementations become thin adapters to standard programs.
Optimize for a small number of concepts and bespoke behaviors, not the smallest
possible number of tool names.

The tool contracts should also make mistakes legible: explicit paths, bounded
inspection, unambiguous edits, and clear failure results. These remain useful
even when models have large context windows and can manage their own intake.

## Responsibility boundaries

- **Open WebUI owns conversations and agent orchestration:** model routing,
  native subagents, conversation compaction, and continuation.
- **Lathe owns the authenticated sandbox connection and tool contracts:**
  per-user sandbox lifecycle, file operations, command execution, interpreter
  identity, and explicit access to running services.
- **The agent operates ordinary sandbox programs:** installation, startup,
  readiness, reuse, and recovery belong to the agent's inspected commands and
  user-approved practices, rather than a Lathe-managed app installer.

`expose` publishes a running service with an explicit access policy. It does not
need to know how an editor, terminal, file browser, or website was installed.
Keeping the access boundary in Lathe is compatible with moving application
management out of it.

Daytona's built-in desktop is a provider capability, not a Lathe-installed
application. `peek(command, args)` observes its screen, accessibility state and
diagnostics; `poke(command, args)` sends input or changes desktop lifecycle.
Most computer use is browser use, so both tools also carry `page.*` verbs for
one shared, visible Chromium (`page.open`, `page.click`, `page.save`...). The
verb names the effect in the tool trace, where pixel coordinates would not.
poke owns startup: it starts a down desktop and launches the browser, while
peek never starts anything.
Commands are a closed, strictly validated vocabulary, not arbitrary API routes.
`expose(target="vnc", access=...)` supplies the human's noVNC connection to the
same screen, through the ordinary preview policy. Private access is strongly
advised, not enforced by target; explicit public access remains an escape hatch,
and the person (not the model) confirms it: a public preview is the one crossing
whose consequence lands on people outside the conversation.
Browser installation, other browsers and Playwright scripting remain ordinary
sandbox program work.

The desktop is shared across conversations and people. Human login requires an
explicit conversational handoff: stop input and screenshots until the human
says ready, then observe afresh. This is coordination, not an enforced control
lock or credential-isolation boundary. Screenshots delivered to OWUI enter
conversation history; logging in grants sandbox software access to that session.

## Optional applications and reference material

`view(path)` loads an image into the agent's visual context; `show(paths)`
displays images or self-contained interactive HTML to the human without adding
their contents to model input. HTML is sandbox-controlled bytes, so Lathe never
trusts OWUI's embed iframe (which may share the OWUI origin) with it: the
document runs in a nested opaque-origin frame under a CSP without fetch,
subresource or form egress. One channel remains: a frame may always navigate
itself, and no CSP directive or sandbox flag prevents it, so a report's script
can send data in a URL and then load a remote page into the embed without
Lathe's CSP (`test_browser.py`, #131). Reports built from untrusted scripts
are therefore not safe to show. OWUI may still accept chat-input messages from that
frame when a user enables same-origin embeds; this is a tolerated affordance
for tinkerers, not a security boundary, and is deliberately undocumented to
agents. Agents bundle assets with ordinary sandbox programs, not a Lathe asset
resolver. Delivery is not a rendering check. Shown content is stored in the
chat record, the bloat that retired `attach()` (#30), so `show` is scoped to
display-sized artifacts with per-file caps; downloads, large data, and live
services go through `expose`. Revisit the caps from usage, not speculation.
Calling both explicitly serves both audiences. Display-only images are assistant
message attachments, not public previews or OWUI file-storage uploads.

File browsers, terminals, IDEs, and static servers are ordinary optional
applications. Lathe ships no app installer, pinned support bundle, cache receipts,
or prepackaged app skills. The agent can use preinstalled programs, reachable
intranet repositories, or other approved sources. Dependencies such as ripgrep
can be supplied that way too; public Internet access is not a core prerequisite.

The internal services manual teaches installation checks, readiness, process
identity, safe shutdown, port negotiation, and private/public proxy boundaries.
Application-specific details live in the mutable agent reference `handbook/`.
The administrator may set `handbook_url` to a public, intranet, or test Markdown
reference. Its default is empty. Lathe displays configured guidance but never
fetches or executes it. Agents consult references when needed and adapt them to
installed versions and actual network access. `docs/` remains exclusively the
public landing page, not an agent handbook.

## Skills grown with consent

Successful procedures can become skills only when the user requests or approves
preserving them. Transagency includes both the capacity developed through
human–agent collaboration and the participant's expanded experience of agency.
Agentic skills support independent sandbox work; transagentic skills support
coordination through Open WebUI. Both develop with the user's choices about
what to remember, automate, share, revise, or forget.

Discovery reads existing `SKILL.md` frontmatter from three scopes. Shared
`~/.agents/skills` provides sandbox-wide defaults; Lathe-specific
`~/.local/share/lathe/skills` overrides those defaults; project
`<project>/.agents/skills` overrides both on a name collision. `XDG_DATA_HOME`
replaces `~/.local/share` when configured. Global and project `AGENTS.md`
discovery is unchanged. Shared skills must not assume other agents have Lathe's
`expose` tool or communicate through Open WebUI.

Discovery neither installs nor creates skills. A first successful app setup is
an opportunity to offer a skill recording the tested version, paths, process
identity, start/stop checks, port-reuse decisions, and upgrade preferences.
Existing skills are read before use, not silently overwritten from the handbook.
Deleting a skill does not trigger regeneration. A later successful use may
prompt another offer, still requiring approval. Binaries, configuration, logs,
and service state stay outside skill directories; secrets and expiring preview
URLs do not belong in saved procedures.

## State

Each user has one persistent sandbox: one thing to explain, and one thing to
reap. Idle pauses it, keeping files, processes and memory together, so there is
no second storage tier with its own rules. Destroying it destroys everything;
Lathe provisions no volume. Important results can be exported or committed to a
remote repository.

Lathe never deletes on its own. Deployments that own the sandbox lifecycle
can allow Lathe to delete a sandbox with the user's interactive confirmation.
Deployments that use externally managed sandboxes can disable creation and
deletion independently. Retention is a policy decision about other people's
forgotten data, owned by an administrator's job outside Lathe.

An explicit pause or confirmed stop uses the provider control plane. Pause
freezes work and keeps memory; stop discards live processes and memory. Both
keep the same sandbox and disk. The next tool that needs the sandbox wakes it,
so rebooting is a stop followed by the original task.

`interpret` deliberately retains conversation-scoped Python state. Native
subagents share the user's filesystem but have their own chat identities and
therefore separate interpreter contexts. File exchange is the explicit bridge
between those computations.
