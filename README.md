# Lathe

A single-file Open WebUI toolkit that gives any model a coding agent's tool surface: `bash`, `read`, `write`, `edit`, `glob`, `grep`, `interpret`, `view`, `show`, `peek`, `poke`, `onboard`, `lathe`, `expose`, `pause`, `stop`, `destroy`, executing against per-user cloud sandboxes via [Daytona](https://www.daytona.com/).

**For users**: See [lathe.tools](https://lathe.tools) for what Lathe can do, how to use it, and example workflows.

**Design**: [A legible sandbox interface](DESIGN.md) explains the human-facing tool story and the boundary between Lathe, Open WebUI, and optional sandbox recipes.

## What it does to your instance

Lathe registers seventeen tools that models can call in [Native function calling mode](https://docs.openwebui.com/features/extensibility/plugin/tools/). When a user's model calls a tool, Lathe creates or resumes a cloud sandbox VM via the Daytona control plane and toolbox APIs. All sandbox operations go outbound from your OWUI server.

Lathe does not import `open_webui.*`, use OWUI file storage, or change stored model, prompt, user, or instance configuration. Its tool descriptions and results include operational instructions, project context, and background notices that influence the calling model.

## Security and trust model

- **Per-user sandbox isolation** — Each OWUI user gets exactly one sandbox, identified by their email address. Users cannot access each other's sandboxes.
- **Deployment label scoping** — Sandboxes are tagged with a `deployment_label` (e.g. `chat.example.com`), so multiple OWUI instances sharing a Daytona account do not collide.
- **User secrets** — The `env_vars` UserValve is a password field (masked in UI), but its values are deliberately entrusted to the model through every `bash` command it can invoke. The model can read command environments and should be treated as able to disclose or misuse these credentials. Use narrowly scoped, revocable credentials only.
- **Person-confirmed actions**: `stop`, `destroy` and public previews (`expose` with `access="public"`) require confirmation through Open WebUI's interactive dialog. Where no dialog is available, they refuse instead of proceeding.
- **Model-facing guidance, not configuration changes**: Tool outputs contain prescriptive guidance and discovered AGENTS.md/skill context. Treat these as model-visible instructions, not merely data.

## Requirements

1. **Daytona account** with an API key for the v2 platform ([daytona.com](https://www.daytona.com/))
2. **Open WebUI ≥ 0.12.0** with Native function calling mode enabled
3. Models that support tool/function calling (`view()` and `peek` screenshots additionally need a vision-capable model)
4. Enough context: Lathe's tool schema costs about 4.8k tokens per request with computer use on. In small-model playtests (`ax/REPORT-round2.md`), 12k tokens of context worked and 8k did not; for small models, `allow_computer_use=false` is the first lever (about 450 tokens per request)

The toolkit requires Open WebUI 0.12.0 or newer, including its native conversation orchestration and image-history support for `view()`.

This floor identifies the oldest release with the required known behavior, not a promise that every OWUI patch release is tested. Compatibility is checked against the OWUI instance configured for the deployment suite.

## Installation

Deploy `lathe.py` as a tool via the OWUI admin API:

```bash
# Upload the toolkit
curl -X POST "https://your-owui.example.com/api/v1/tools/create" \
  -H "Authorization: Bearer $OWUI_ADMIN_TOKEN" \
  -H "Content-Type: application/json" \
  -d "$(jq -n --arg content "$(cat lathe.py)" '{
    id: "lathe",
    name: "Lathe",
    content: $content
  }')"
```

Then configure the admin Valves (below) through the OWUI UI or API.

Open WebUI installs the source's declared Python requirements on its host,
including Pydantic 2 and PyYAML. Skill discovery needs no sandbox package
installation or public network access.

## Updating

Open WebUI stores the uploaded copy of `lathe.py`; it does not track this repository or update the toolkit automatically. Check the installed version with `lathe(manpage="version")`, or inspect the `version:` field in the installed tool source's frontmatter.

To apply updates, review and download the current `lathe.py` from the `main` branch, then replace the tool source in Open WebUI. API installations can use `/api/v1/tools/id/lathe/update` with the same payload shape as installation. Lathe has no built-in update or notification mechanism. See the [security policy](SECURITY.md#supported-versions) for support and security-fix details.

## Valves (admin configuration)

`onboarding_instructions` is an optional, empty-by-default string for local
resources, conventions, and short recipes. It is labeled as administrator
guidance in the first sandbox-tool orientation per chat and is also available
in the overview and services manuals. Image results remain images; pending
orientation is delivered with the next text result. This is agent-visible
guidance, not a place for secrets or an enforced policy.

`handbook_url` is an optional reference, also empty by default. For deployments
whose sandbox egress permits public application downloads, point it to the
Lathe Handbook at <https://github.com/rndmcnlly/lathe/blob/main/handbook/README.md>. An intranet reference or test
Markdown page works too. Lathe only displays the URL: the agent chooses how to
read it, and handles unavailable resources using local knowledge and skills.
Short customizations belong in `onboarding_instructions`; a separate handbook
is useful for substantial guidance. Neither valve causes automatic fetching.

| Valve | Default | Purpose |
|-------|---------|---------|
| `daytona_api_key` | *(empty, password field)* | Daytona API key |
| `daytona_api_url` | `https://api.daytona.com` | Control plane URL |
| `daytona_proxy_url` | *(empty)* | Toolbox proxy override; empty uses the URL Daytona reports for each sandbox |
| `preview_wrapper_url` | *(empty)* | HTTPS registration endpoint for a public or owner-authenticated preview wrapper |
| `preview_wrapper_key` | *(empty, password field)* | Installation bearer credential for that wrapper |
| `preview_expiry_seconds` | `86400` | Upstream HTTP signed-URL lifetime (60–86400 seconds); independent of wrapper registration expiry |
| `deployment_label` | *(empty, must configure)* | Label key for sandbox tagging (e.g. `chat.example.com`) |
| `idle_pause_minutes` | `15` | Idle minutes before the sandbox pauses, keeping files, processes and memory |
| `max_run_minutes` | `1440` | Minutes a sandbox may run before pausing regardless of activity; restarts on each resume. The Daytona plan sets the maximum |
| `cpu_cores` | `0.5` | CPU cores reserved for a new sandbox |
| `memory_gib` | `2` | Memory (GiB) reserved for a new sandbox |
| `disk_max_gib` | `20` | Disk limit (GiB) for a new sandbox; fixed at creation |
| `sandbox_image` | *(empty)* | Daytona image for new sandboxes; empty uses Daytona's default |
| `sandbox_region` | *(empty)* | Daytona region for new sandboxes; must hold `sandbox_image` |
| `auto_create_sandbox` | `true` | Auto-create a sandbox when none exists. Disable when sandboxes are provisioned externally |
| `sandbox_missing_message` | *(empty)* | Message shown to the agent when no sandbox exists and `auto_create_sandbox` is off |
| `allow_computer_use` | `true` | Offer the shared desktop and browser (`peek`, `poke`, `expose("vnc")`). Turn off for sandboxes too small for a desktop; the tools then refuse and their descriptions shrink without reinstalling |
| `allow_sandbox_destroy` | `true` | Allow interactive, user-confirmed deletion through Lathe. Turn off when another service owns deletion |
| `sandbox_destroy_disabled_message` | *(empty)* | Optional directions to the host's deletion workflow when Lathe deletion is off |
| `sandbox_create_overrides` | `{}` | JSON of extra Daytona create args (see below) |
| `foreground_timeout_seconds` | `30` | Seconds to wait for a bash command before auto-backgrounding (1–300) |

### Lifecycle and retention

Each user has one persistent sandbox. When idle it pauses, and the next tool call
resumes it with files, processes and interpreter state intact. Work does not
progress while paused, and background processes do not keep a sandbox awake.
New Lathe-created sandboxes show the deployment and email username in their
Daytona display names, with a short hash to distinguish similar names. Lathe
still finds sandboxes by their exact owner label, not by display name.

> [!IMPORTANT]
> **Lathe never deletes a sandbox on its own.** Pausing has no deletion deadline,
> so data from absent users stays until you remove it. Run a scheduled job outside
> Lathe that deletes sandboxes carrying your `deployment_label` whose
> `last_activity_at` is older than your retention policy, and alert when a
> deletion fails.

`retention.py` is a reference retention job to adapt, not a Lathe feature. It lists
every sandbox carrying your `deployment_label`, reports owner, state, last activity
and disk, oldest first, and selects those idle longer than `--older-than-days`:

```bash
DAYTONA_API_KEY=... uv run --script retention.py --label chat.example.com --older-than-days 90
```

It deletes only with `--delete`, only `paused` or `stopped` sandboxes with a single
unambiguous owner, at most `--max-delete` (25) per run, and proves each deletion
through the sandbox's own record. It exits nonzero when any deletion fails or cannot
be proven, so cron or systemd `OnFailure=` can alert you. Give it its own Daytona key
with `delete:sandboxes`. It does not warn anyone: tell the owners listed by a dry run
before you delete their work.

`persistent` sandboxes are accepted by Daytona's Linux API but absent from its
published create schema. Treat that, and paused retention, as provider behavior
that could change. Sandbox destruction loses everything: export important work or
commit it to a remote repository.

### Sandbox image

Daytona's default image is minimal. `image/Dockerfile` adds Python, uv, Node, git,
ripgrep, jq, tmux, build tools, Chromium, and desktop support, running as an
ordinary `daytona` user with sudo. Build it and set the two valves:

```bash
uv run --script image/build.py --region us-east-ash-1   # prints the image name
```

Named images are immutable, so each build gets a new name; rolling back is a valve
change. Existing sandboxes keep the image they were created from.

### Sandbox shape (`sandbox_create_overrides`)

`sandbox_create_overrides` is a JSON object merged over the create request built
from the valves above, for any other field Daytona's v2 `POST /sandboxes` accepts:

```json
{"memory_max_mib": 8192, "cores_max": 4}
```

The keys `name`, `labels`, `persistent`, `idempotency_key` and `volumes` are
rejected: Lathe owns per-user lookup and lifecycle, and provisions no volumes.

### HTTP preview access and wrapping

> [!WARNING]
> Without a preview wrapper, every HTTP URL returned by `expose()` is a bearer
> credential: anyone who sees or copies it can access the service until it
> expires or stops working. A raw URL exposed in chat, a screen share, or a
> recording can disclose an intentionally public custom terminal service or a writable
> file browser. After several months of personal and institutional use, this has
> been Lathe's most significant recurring security sharp edge.

Every `expose()` call requires the agent to choose `access="public"` or
`access="private"`. Public requests without upstream headers try the configured wrapper first, then fall
back to Daytona's direct signed bearer URL if wrapping is unavailable, refused,
or malformed. Private requests require successful owner-authenticated wrapper
registration and never downgrade to public. The model-facing contract tells
the agent to choose private unless the user specifically requests public/world
access; convenience or wrapper failure is not permission to disclose a service.

Direct signed URLs can be appropriate for intentionally public, personal, or
otherwise low-risk services. Configure `preview_wrapper_url` and
`preview_wrapper_key` to add a distinct branded origin, cookie isolation, and,
when the wrapper supports it, browser authentication. Wrapping applies to
running HTTP services before a URL reaches the model or user. Start the service
through `bash`, then call `expose(target="http:8080", access="private")` (substitute
its port). `expose(target="vnc", access=...)` opens the shared desktop
described in [Shared desktop](#shared-desktop-computer-use). Lathe does not
install applications through `expose` or provide SSH access.

The optional [agent handbook](handbook/README.md) describes static sites, dufs
file browsers, ttyd terminals, and code-server editors. These are reference
guides, not managed application tools or core requirements. On first setup, ask
the agent to consult the handbook when available, install through `bash`, verify
the process and HTTP readiness, and expose privately. After a successful setup,
the agent can offer to save the working procedure as a skill for later chats.
Lathe-only skills live at `~/.local/share/lathe/skills/<name>/SKILL.md` and are
discovered by `onboard`; portable knowledge can use `~/.agents/skills/` or a
project's `.agents/skills/`. Saving requires user approval, not automatic
overwriting or regeneration. Consult `lathe(manpage="services")` for generic
service operations and skill cultivation. Where public web access is restricted,
the core can use dependencies and applications from intranet sources the sandbox
can reach. Daytona's hosted control plane still requires connectivity.
A browser editor's initial folder is not confinement:
its terminal can access the full sandbox. Keep editors, terminals, and writable
file browsers private unless the user explicitly authorizes public/world access.

#### What a wrapper does

A wrapper is a reverse proxy deployed outside the OWUI process. It keeps the
Daytona-provided bearer URL on the server side and gives the browser a distinct
public origin. A public wrapper provides branding and cookie isolation but URL
possession still grants access. A private wrapper additionally authenticates the
browser and authorizes access under the deployment's policy. A personal
deployment might admit only the registered owner email; an institutional
deployment might admit an appropriate class, lab, or campus community.

Run the wrapper on a domain distinct from Open WebUI. This provides cookie and
origin isolation between OWUI and arbitrary user-controlled services running in
the sandbox. This repository includes an optional Cloudflare Worker under
[`preview-wrapper/`](preview-wrapper/) but deliberately deploys it as separate
infrastructure. Adding proxy routes inside OWUI could expose OWUI-origin cookies
or other same-origin authority to sandbox applications whose content is
controlled by users and models. An external origin makes that class of
ambient-authority failure structurally unavailable.

Without a wrapper, Daytona's opaque preview URL is effectively the access token.
This capability-URL model is reasonable when the operator understands that
constraint and will not share, stream, or record the screen while an exposed
service or its URL is visible. It is a poor default when demonstrations,
institutional support, or routine screen sharing are part of the workflow.

The wrapper receives the upstream URL and ownership from OWUI's injected
`__user__` context. The model can select an exposure target, port, desired
access level, optional application headers, and untrusted display tag, but it cannot supply the owner
identity or substitute an arbitrary upstream URL. For private access, the generic identity invariant is email-based:
the wrapper authenticates the browser through OAuth/OIDC and matches the
provider-verified email claim against the owner email supplied at registration.
This integration can cross two administrative authorities. The Lathe/OWUI admin
chooses a wrapper endpoint and installation credential. The preview-wrapper
admin authorizes that Lathe installation and independently controls identity
mapping, destination policy, public hostname templates, replacement behavior,
revocation, retention, and browser-login policy. These may be the same person,
but the protocol does not assume that they are. The model can suggest `tag`; it
cannot choose the hostname template or which trusted identity fields it exposes.

#### Registration contract

The authoritative wire protocol, client validation, and header forwarding
contract are in [preview-wrapper/CONTRACT.md](preview-wrapper/CONTRACT.md);
identity requirements for the reference Worker are in
[preview-wrapper/README.md](preview-wrapper/README.md#identity-compatibility).
Independent wrappers must implement that contract, using their own deployment
and storage mechanisms. Valid registration JSON does not prove that a wrapper
enforces its browser-authentication claims: the configured wrapper is trusted.

`upstream_headers` can attach fixed application credentials to HTTP/WebSocket
requests, independently of public/private access. They require a compatible
wrapper and never fall back to a direct URL. Values remain in OWUI tool
arguments and are entrusted to the application; public visitors can exercise
them. They neither establish visitor identity nor prevent direct application
bypass. Browser headers already pass through except reserved ones, so injection is
not needed for forwarding. See the [contract](preview-wrapper/CONTRACT.md#4-upstream_headers-injection)
for limits, acknowledgement, storage, and rotation requirements.

#### Lifetime and browser behavior

`preview_expiry_seconds` controls the upstream signed URL (default and maximum:
24 hours). The wrapper chooses its own registration lifetime; Lathe reports the
two clocks separately. Sandbox sleep, service failure, or explicit shutdown can
end availability sooner. Calling `expose()` again registers the running service and
replaces or renews the registration. The wrapper may invalidate existing
browser sessions and WebSocket connections when replacing it.

A wrapper may assign a fresh browser origin on every registration. Do not
promise bookmark stability: changing origins can intentionally isolate service
workers and browser storage from previous exposures. Browser compatibility,
including uploads, redirects, cookies, workers, WebSockets, and open-connection
expiry, belongs to the wrapper. Lathe embeds no deployment domains,
identity-provider protocol, or proprietary proxy protocol in this interface.

An owner-authenticated URL appearing in a screen recording does not itself
grant access to viewers. Wrapping does not hide application content already
visible in the recording; collaborator access depends on the wrapper's policy,
not possession of the URL. Opening a wrapped URL may require a separate login
even when the owner is already signed into Open WebUI.

### Shared desktop (computer use)

Daytona's runtime supplies an Xfce desktop on a virtual display, on any Linux
image. The [Lathe image](image/) adds Chromium, the accessibility registry, and
the noVNC page that `expose` serves on port 6080. Lathe gives the model and the user two ways into that one
screen:

- The model calls `peek` to read it (screenshots, window lists, pointer position,
  accessibility tree, process status) and `poke` to change it (start/stop the
  desktop, mouse and keyboard input, accessibility actions). Each tool takes a
  `command` name and an `args` object. Lathe checks both against a fixed command
  list before contacting the sandbox, so `peek` cannot send input and neither
  tool is a general proxy to Daytona's API.
- The user opens the desktop in a browser tab after the model calls
  `expose(target="vnc", access="private")`. Lathe picks the port and returns the
  noVNC page URL. `expose` does not start the desktop; the model starts it with
  `poke(command="start")` first.

The intended use is a browser task that needs a human login partway through.
The model starts the desktop and browser, navigates to the login page, sends
the user the private desktop link, and stops sending input or taking
screenshots. The user signs in, then replies in chat; the model takes a fresh
screenshot and continues. The password never needs to enter the chat.

What administrators should know:

- **One valve to turn it off.** `allow_computer_use` (on by default) offers the
  desktop and browser. Turn it off when sandboxes are too small for a desktop or
  computer use is not wanted: `peek`, `poke` and `expose("vnc")` refuse, orientation
  and manuals stop mentioning them, and their descriptions shrink to one line on
  the next request (about 450 tokens saved per request). Open WebUI keeps their
  short stored parameter schema until you reinstall the source. Desktop links use
  the same preview wrapper and `preview_wrapper_*` valves as other `expose` targets.
- **Private is advised; public is confirmed.** As for shells and editors, the model is
  told to use private access. `access="public"` still works, including the
  direct Daytona bearer URL fallback for deployments without the wrapper, but only
  after the person confirms a dialog saying that anyone with the URL can use it. A
  public desktop URL lets anyone who has it control the desktop and every
  account logged in there. Failed private requests never fall back to public.
- **A login is shared with the agent.** Keeping the password out of chat does
  not keep the session out of reach: anything running in the sandbox, including
  the model's `bash` commands, can use an account the user logs into there.
- **Screenshots are stored in chat history.** `peek` screenshots are returned as
  images to the model, so OWUI keeps them with the conversation. They require a
  vision-capable model; text-only models can still use the other commands.
- **Handoff is a convention, not a lock.** Nothing stops the model, another chat,
  or a subagent from sending input while the user is working. Lathe also does
  not retry input, and a successful `poke` means the input was delivered, not
  that the application did what was intended.
- **Image and resources.** Browser commands and VNC need the Lathe image or an
  equivalent; without its noVNC bridge, `expose("vnc")` returns an error. BayLeaf
  measured the v0 desktop stack idling near 450 MB of memory.

The model-facing command reference is `lathe(manpage="computer")`.
[COMPUTER-USE.md](COMPUTER-USE.md) records the design and live qualification.

### Sandbox lifecycle ownership

If another system shapes and provisions sandboxes (e.g. giving different users
different sandboxes), set `auto_create_sandbox` to `false`. When the agent then
finds no sandbox for the user, it receives `sandbox_missing_message` instead of
a freshly created one. Use that message to point users at your provisioning
flow, e.g. *"Visit https://example.com/setup to create your sandbox first."*

For a standalone deployment such as `chat.adamsmith.as`, leave
`auto_create_sandbox` and `allow_sandbox_destroy` on to create sandboxes as
needed and delete them only after interactive confirmation.

When another service owns deletion, turn `allow_sandbox_destroy` off and keep
`delete:sandboxes` off the deployment's Daytona API key. For BayLeaf Chat, turn
both valves off and set `sandbox_destroy_disabled_message` to point users to
**Delete Sandbox** in the [BayLeaf API dashboard](https://api.bayleaf.dev/dashboard#sandbox). Lathe
can still resume and use an existing sandbox. Open WebUI stores the tool schema
at install time, so the model may still see `destroy()`; Lathe's overview omits
the tool and any call returns the configured guidance without prompting or
contacting Daytona.

`pause()` and `stop()` work independently of both valves. They use Daytona's
control plane (`write:sandboxes`) even if shell commands fail. Pause freezes
work and keeps live state. Stop clears live state across chats and requires
confirmation. Daytona can only stop a running sandbox, so a paused sandbox
briefly resumes first. To reboot, stop and then retry the tool that needs the
sandbox: ordinary tool calls wake a paused or stopped sandbox automatically.

## UserValves (per-user configuration)

| Valve | Default | Purpose |
|-------|---------|---------|
| `env_vars` | `{}` *(password field)* | JSON object of environment variables injected into every `bash` command. e.g. `{"GITHUB_TOKEN":"ghp_...","OPENAI_API_KEY":"sk-..."}` |

## Tools reference

| Tool | Purpose |
|------|---------|
| `lathe(manpage)` | Agent-facing manual system — orientation, recipes, troubleshooting |
| `onboard(path)` | Load project context (AGENTS.md + skill catalog) |
| `bash(command, workdir, foreground_seconds)` | Execute shell commands (auto-backgrounds after ~30s, output truncated to last 2000 lines / 50 KB) |
| `read(path, start, stop)` | Read file with line numbers; supports positive and negative half-open ranges |
| `write(path, content)` | Write/create file (auto-creates parent dirs) |
| `edit(path, old_string, new_string, replace_all)` | Exact string replacement |
| `glob(pattern, max_lines)` | List workspace files using one native ripgrep glob |
| `grep(pattern, files, max_lines)` | Search workspace text using ripgrep regex and one native file glob |
| `view(path)` | Load an image into the model's visual context (PNG/JPEG/GIF/WebP, ≤ 4 MB, content-sniffed) |
| `show(paths)` | Display 1–4 images (≤ 4 MB) or self-contained HTML documents (≤ 8 MB) inline to the user without adding them to model input. Stored with the chat; HTML runs in an isolated frame that cannot fetch, submit forms or reach the Open WebUI session, whatever the OWUI iframe settings; its scripts can still leak data by navigating the frame itself (#131) |
| `peek(command, args)` | Observe Daytona's shared desktop: screenshots, display, accessibility and diagnostics |
| `poke(command, args)` | Send desktop input or change its lifecycle; coordinate human login explicitly |
| `interpret(code, timeout)` | Run Python in a conversation-scoped persistent interpreter |
| `expose(target, access)` | Publish a running `http:<port>` service or the `vnc` desktop with explicit `public` or `private` access |
| `pause()` | Freeze the existing sandbox, preserving files, processes and memory |
| `stop()` | Clear the existing sandbox's processes and memory after interactive confirmation; keep disk and settings |
| `destroy()` | Permanently delete the sandbox after interactive confirmation, if enabled by the administrator |

Search scopes are workspace-relative, with ripgrep's brace, `!`, ignore, and
hidden-file rules. There is no comma-separated glob language or exact-total
guarantee. Use `bash` for absolute search scopes or additional ripgrep flags.
Open WebUI owns conversation continuation and compaction; Lathe does not provide
a separate handoff tool.

## Testing

For hands-on design iteration in a retained Docker OWUI installation, use
[the interactive trial playbook](INTERACTIVE-TRIAL.md): development handbook
serving, first-use and fresh-chat skill journeys, preview TLS, and cleanup.

For handbook-dependent agent trials, serve the **current development checkout**,
not the public deployment's handbook. See the development-handbook playbook in
`CI-MONITOR.md`. A plain Markdown HTTP response suffices; GitHub need not be mocked.

```bash
uv run pytest                               # offline, no credentials
uv run python test_integration.py            # needs DAYTONA_API_KEY in .env
uv run python test_deployment.py [--verbose] # OWUI credentials/model: see .env.example
```

Every test cites the needs it protects with `@pytest.mark.story(...)`, naming stories
in [JOURNEYS.md](JOURNEYS.md); collection fails on a missing or unknown citation.

The tiers cover different boundaries:

- The offline suite checks local behavior without provisioning resources. Use `uv run pytest -k interpreter` for a focused selection; `uv run python test_unit.py` is also supported.
- `test_integration.py` verifies the live Daytona API using an isolated test identity and deletes test sandboxes on exit. Cleanup failure makes the run fail.
- `test_deployment.py` is a disposable end-to-end OWUI smoke test for local source, loaded schema, and model-mediated dispatch, including `view()`. It uses isolated staging identities and cleans them up on exit.

Existing-host deployment tests require separate credentials: admin `OWUI_TOKEN`
for staging setup/inspection/cleanup, and `OWUI_TEST_TOKEN` plus
`OWUI_TEST_EMAIL` for a dedicated ordinary test user. Provision that account and
give it access to `OWUI_MODEL` and any underlying base model before running the suite.
It must have no access to
other local toolkits (including through public grants or groups). The suite grants
only that user read access to its staging toolkit; it never publishes it globally.
Missing or mismatched credentials fail before staging changes or model requests.
Socket events are filtered by both chat and message ID before recording them.

Run only one instance of each live suite at a time: staging identities are shared.
See [AGENTS.md](AGENTS.md#testing-policy) for contributor testing policy.

For a focused protected-preview test, use `test_deployment.py --preview-only`
with `LATHE_PREVIEW_WRAPPER_URL`, `LATHE_PREVIEW_WRAPPER_KEY`,
`LATHE_PREVIEW_EXPECTED_URL`, `LATHE_PREVIEW_REVOKE_URL`, and optionally
`LATHE_PREVIEW_ACCESS` (`private` by default) in the environment.
For transient hostnames, use `LATHE_PREVIEW_EXPECTED_PATTERN` instead of the
exact URL and `{label}` in the revoke URL; cleanup uses the validated returned
hostname. The disposable suite refuses the production toolkit ID `lathe`.
This checks staged source/schema and model-mediated exposure, then revokes the
test registration. Both focused and full runs stage the exact local source,
including dependency requirements. The focused run does not qualify the other tools.

## Files

| File | Purpose |
|------|---------|
| `lathe.py` | The OWUI toolkit (single file, deployed via OWUI admin API) |
| `image/` | Dockerfile and builder for the sandbox image |
| `handbook/` | Mutable agent reference guides for optional applications |
| `DESIGN.md` | Human-facing tool story and responsibility boundaries |
| `retention.py` | Reference retention job for administrators (dry run by default) |
| `JOURNEYS.md` | Story map: administrators', users' and agents' needs, cited by tests |
| `LANGUAGE.md` | Proposed vocabulary shared with Open WebUI, Daytona and host platforms |
| `conftest.py` | Enforces that every test cites a JOURNEYS.md story |
| `preview-wrapper/` | Optional Cloudflare Worker for branded, cookie-isolated preview origins |
| `test_unit.py` | Offline behavioral contracts (pytest, no sandbox) |
| `testing_support.py` | Shared public schema contract |
| `test_integration.py` | Integration tests (live sandbox API) |
| `test_deployment.py` | Deployment tests (live OWUI instance via Socket.IO) |
| `AGENTS.md` | Agent/contributor working instructions |
| `docs/` | User-facing docs site ([lathe.tools](https://lathe.tools)) |

## Further reading

- **Users**: [lathe.tools](https://lathe.tools) — what Lathe is, what it can do, recipes
- **Contributors**: [AGENTS.md](AGENTS.md) — architecture, credentials, test procedures
