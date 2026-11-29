# Lathe: ubiquitous language

Status: adopted for `docs/` (the public landing page) and for `lathe.py`'s
model-facing text (tool descriptions, manuals, notices, confirmations; Lathe
2.1.2), 2026-11-28. Proposed for the README and other documents. Private helper
docstrings and comments may keep implementation words (chat state, harness
message, snapshot script). Once adopted
everywhere, "Avoid" words become lint targets. [JOURNEYS.md](JOURNEYS.md) uses
these terms.

Decided while aligning `docs/`: person-facing text says **workspace folder**, not
bare "workspace", so it cannot be read as the whole sandbox or Open WebUI's
Workspace menu; and "the agent" is the actor, while "the model" names the
runtime the administrator selects.

Lathe sits between three vocabularies it does not own: Open WebUI's (Tools,
Valves, chats), Daytona's (sandboxes, toolbox, `persistent`, `pause`), and those of
the constellations that host it (such as BayLeaf's [LANGUAGE.md](https://github.com/bayleaf-ucsc/bayleaf/blob/main/LANGUAGE.md)).
Lathe's words should be the ones a person reads in a tool result or the README;
upstream words stay inside code that talks to the upstream.

## The shape

```
Constellation        = a deployment plus the systems around it that Lathe relies on or shares with
  Deployment         = one Open WebUI instance running the Lathe toolkit, named by its deployment label
    Administrator    = configures valves; owns credentials, retention and the preview wrapper choice
    User             = an Open WebUI account; owns at most one sandbox in this deployment
      Conversation   = an Open WebUI chat; scopes orientation, the interpreter and notices
        Agent        = the model in that conversation, acting through Lathe's tools
  Sandbox            = the owner's persistent Daytona sandbox: files, processes, memory, desktop
    Workspace        = /home/daytona/workspace, where tools start and search
  Preview            = access to a service running in the sandbox, through a preview wrapper or a direct URL
  Neighbors          = other clients of the same sandbox (another surface's apps and agents, a provisioner, a retention job)
```

## People and roles

**Administrator.** The Open WebUI admin who installs Lathe and sets its valves.
Holds the Daytona key, the preview wrapper key and the creation, deletion and
retention decisions. Often also the operator.

**Operator.** Whoever runs the constellation: the provisioner, preview wrapper,
retention job and any other surface that shares sandboxes. On a standalone
deployment the operator is the administrator; on BayLeaf it is BayLeaf's operator.

**User.** An Open WebUI account holder who turns on the Lathe toolkit. Identified
to Lathe by the email Open WebUI injects, never by anything the agent says.

**Owner.** The user a sandbox belongs to, by its exact owner label. Every sandbox
has exactly one owner; "my sandbox" always means the owner's.

**Agent.** The model calling Lathe's tools in one conversation. Native subagents
are agents too, with their own conversation identity.

**Link holder.** Anyone who receives a preview URL: a collaborator, a class, a
stranger who found it. Has no Open WebUI account necessarily, and no relation to
Lathe except the link. (BayLeaf's faction word is *Outsider*.)

**Maintainer.** Someone changing Lathe itself: tests, releases, the wrapper contract.

## Sandbox

**Sandbox.** The owner's one persistent Daytona sandbox in this deployment. *Avoid:*
VM, machine, box, computer, workspace (for the whole sandbox). "Sandbox VM" survives
in the toolkit frontmatter and README tagline; retire it there.

**Workspace.** The directory `/home/daytona/workspace` inside the sandbox: the
default `workdir` and the root of `glob` and `grep`. Not the sandbox, and not Open
WebUI's "Workspace" menu.

**Deployment label.** The valve-set label key that scopes sandboxes to one
deployment, so deployments sharing a Daytona account never collide.

**Owner label.** The label carrying the owner's email. Lathe finds a sandbox only
by owner label; the display name is for people reading the Daytona console.

**Association.** The result of finding the owner's sandbox: none, exactly one, or
ambiguous (more than one, which refuses use and destruction).

**Lifecycle states.** Aligned with BayLeaf's, so a constellation needs no
translation table:

| State | What is kept | How it is reached in Lathe |
|---|---|---|
| **running** | everything; programs progress | any tool that needs the sandbox wakes it |
| **paused** | files, processes, memory; nothing progresses | `idle_pause_minutes` without activity, `max_run_minutes` of running, or `pause()` |
| **stopped** | files and settings; programs and memory are gone | `stop()` with confirmation, or an operator |
| **deleted** | nothing | `destroy()` with confirmation, if allowed, or the operator's retention job |

*Avoid:* sleep, asleep, hibernate, archive (Daytona's archive tier is not used by
Lathe), suspend. *Waking* is the person-facing verb for any return to running;
"resume" and "start" are Daytona's and stay in code.

**Create.** Make the owner's sandbox when none exists, if `auto_create_sandbox`
allows it. Otherwise Lathe returns the **missing-sandbox message**.

**Destroy / delete.** `destroy()` is the tool; **deleted** is the state. Lathe never
deletes on its own; a **retention job** outside Lathe does, on the administrator's
policy.

**Sandbox image.** The Daytona image new sandboxes start from (`sandbox_image`).
The **Lathe image** is the one built from `image/`. Existing sandboxes keep theirs.

**Sandbox shape.** CPU, memory, disk and region at creation; fixed afterwards
except by the provider.

**Egress.** What the sandbox can reach on the network, set by the Daytona account
or the constellation, not by Lathe. Lathe's manuals teach how to tell and what to do.

## Telling the agent

**Tool result.** What a tool returns to the agent. Also part of the user interface:
the person reads tool names and results as the story of the work (DESIGN.md).

**Orientation.** The short context Lathe adds to the first sandbox-tool result in a
conversation: sandbox facts, skill catalog, administrator guidance. May repeat once
per worker. *Avoid:* first-call snapshot (in prose), welcome.

**Onboarding.** `onboard(path)`: the agent asks for a project's AGENTS.md and skills.

**Manual.** `lathe(manpage)`: overview plus task pages (interpret, background,
services, computer, egress, version). "Manpage" is the parameter name.

**Administrator guidance.** The `onboarding_instructions` valve, labeled as such in
orientation. Advice, never policy enforcement, never secrets.

**Handbook.** The optional reference at `handbook_url`; displayed, never fetched by
Lathe. The repository's `handbook/` is one such reference.

**Skill.** A `SKILL.md` directory found in three scopes: shared (`~/.agents/skills`),
Lathe (`~/.local/share/lathe/skills`), project (`<project>/.agents/skills`), later
scopes winning on a name collision. Saved only with the user's consent.

**Notice.** A message Lathe queues for the agent and delivers with a later text tool
result: a background completion, orientation, a lifecycle warning. Nothing wakes an
idle conversation. *Avoid in prose:* harness message (fine in code comments).

## Work in the sandbox

**Command.** One `bash` call. **Foreground** until `foreground_timeout_seconds`, then
a **background job** with log files and a completion notice.

**Interpreter.** The conversation-scoped Python process behind `interpret`. Its
**interpreter state** (variables, imports) survives pauses, not stops. *Avoid:* REPL
session, kernel, Python session (in prose for people).

**View vs. show.** `view` puts an image into the agent's input; `show` puts images or
an HTML document in front of the person and not into the agent's input. Both are
stored with the conversation in Open WebUI.

**Desktop.** The sandbox's shared graphical screen (Daytona computer use). **Page**
verbs act on the one shared browser on it. **Handoff** is the conversational
convention for a person's login on the desktop; it is not a lock.

## Previews

**Expose.** Publish an already-running service (`http:<port>`) or the desktop
(`vnc`) as a preview. Never starts the service.

**Preview.** What `expose` returns: a URL, an access policy and a lifetime.
*Avoid:* share link, tunnel, port forward. BayLeaf's "preview link" is the same thing.

**Access policy.** **Private** (only the owner, verified by the wrapper's sign-in) or
**public** (anyone with the URL). Required on every call; private never downgrades.

**Preview wrapper.** A service (such as `preview-wrapper/` or BayLeaf's gateway)
that registers previews and fronts them on random hostnames. Its protocol is
`preview-wrapper/CONTRACT.md`. *Avoid:* proxy (ambiguous with Daytona's).

**Direct URL.** Daytona's signed bearer URL. Possible only for public, headerless
previews when wrapping is unavailable.

**Lease.** How long a registration lives at the wrapper. Separate from the upstream
URL's lifetime (`preview_expiry_seconds`) and from whether the service or sandbox is
running.

**Upstream headers.** Fixed headers the wrapper injects; require the wrapper's
acknowledgement, with no direct fallback.

## Qualifying

**Offline suite** (`uv run pytest`), **integration suite** (live Daytona), **deployment
suite** (live Open WebUI and model), **monitor** (fresh Docker Open WebUI with real
providers), **interactive trial** (a person in a retained installation), **demo**
(recorded session). **Qualification** is the claim a tier supports, for a named
version, against a named host.

## Mapping to neighbors' words

| Lathe | Open WebUI | Daytona | BayLeaf |
|---|---|---|---|
| toolkit | Tool (Integrations in newer menus) | | Code Sandbox toolkit |
| conversation | chat | | conversation |
| administrator | admin | | operator (for Chat) |
| sandbox | | sandbox | sandbox |
| running / paused / stopped / deleted | | running / paused / stopped / deleted, plus transitional states | running / paused / stopped / deleted |
| waking | | start, resume | waking |
| preview | | preview URL, signed URL | preview link |
| preview wrapper | | | preview gateway |
| owner label | | label | |
| administrator guidance | Valve | | |

## Open

- Is "Constellation" the right word, or does "host platform" read better to admins
  who have never heard of BayLeaf? It is used here because a deployment's
  neighbors are several systems, not one platform.
- Decided for 2.1.2: tool text keeps bare "workspace", because its absolute path
  (`/home/daytona/workspace`) always appears nearby and agents already know the
  word; person-facing text says "workspace folder". Revisit if an AX report finds
  agents treating the workspace as the whole sandbox.
- The Daytona column is read from the state strings `lathe.py` handles, not from
  Daytona's published schema; confirm it against the live API before adopting.
