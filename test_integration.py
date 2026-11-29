#!/usr/bin/env python3
"""Live Daytona contract tests for Lathe.

These tests call ``Tools`` directly. They verify the boundary between Lathe and
Daytona, but deliberately do not claim to cover Open WebUI loading or dispatch.

Stories carried (JOURNEYS.md): lathe:first-call-just-works,
lathe:long-work-backgrounds, lathe:python-state-persists,
lathe:many-workers-one-truth (independent Tools instances, not live OWUI workers),
lathe:return-after-absence, lathe:told-what-was-lost, lathe:input-refuses-ambiguity,
lathe:web-results-saved-whole, lathe:person-sees-the-desktop,
lathe:dead-service-not-shared, lathe:neighbors-share-sandbox (processes,
a listener and a shared skill created through Daytona's toolbox, not Lathe,
coexist with Lathe's tools, pause and stop), lathe:works-without-public-internet
(a second sandbox with all egress blocked), lathe:tests-leave-nothing.

Usage:
    uv run python test_integration.py

Requires ``DAYTONA_API_KEY`` in the environment or ``.env``, and the image from
``image/build.py`` named by ``LATHE_TEST_IMAGE`` (with ``LATHE_TEST_REGION``).
"""

import asyncio
import json
import re
import os
import sys
import time
import traceback
import uuid

import httpx
from dotenv import load_dotenv

from lathe import Tools, _api, _execute, _find_sandbox, _headers, _toolbox
from test_deployment import labelled_sandboxes


load_dotenv()

_SANDBOX_TRANSITIONS = {"stopping", "pausing", "starting", "restoring"}

API_KEY = os.environ.get("DAYTONA_API_KEY", "")
DEPLOYMENT_LABEL = "lathe-integration-test"
TEST_EMAIL = "runner@lathe-integration.test"
# Owner of the disposable egress-blocked sandbox, distinct from the main one.
EGRESS_EMAIL = "egress@lathe-integration.test"
WORKSPACE = "/home/daytona/workspace"
# A neighbor (managed app or another surface's agent) keeps its own state here.
NEIGHBOR_HOME = "/home/daytona/.local/share/neighbor-app"
NEIGHBOR_PORT = 8790
# Name -> [sha256, mtime_ns] per entry, plus the directory's own mtime: any
# write, rewrite, creation or deletion by Lathe inside the directory shows.
FINGERPRINT = (
    "import hashlib,json,os,sys; d=sys.argv[1]; "
    "e={n: [hashlib.sha256(open(os.path.join(d,n),'rb').read()).hexdigest(), "
    "os.stat(os.path.join(d,n)).st_mtime_ns] for n in sorted(os.listdir(d))}; "
    "e['.']=os.stat(d).st_mtime_ns; print(json.dumps(e, sort_keys=True))"
)

# 1x1 transparent PNG, used to exercise view().
PNG_B64 = (
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
)


class Results:
    def __init__(self):
        self.scenarios = 0
        self.failed = 0

    async def run(self, name, fn):
        self.scenarios += 1
        print(f"\n-- {name} --")
        try:
            await fn()
            print(f"  PASS: {name}")
            return True
        except Exception as exc:
            self.failed += 1
            print(f"  FAIL: {name}: {type(exc).__name__}: {exc}")
            traceback.print_exc()
            return False


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


async def emitter(event):
    data = event.get("data", {})
    description = data.get("description")
    if description:
        print(f"  status: {description}")


async def confirmed(_event):
    return True


async def _delete_test_sandbox(tools: Tools, client, sandbox_id, emails):
    """Delete one sandbox by ID, only if its authoritative record is a test owner's."""
    url = _api(tools.valves, f"/sandboxes/{sandbox_id}")
    current = await client.get(url, timeout=30)
    if current.status_code == 404:
        return
    current.raise_for_status()
    item = current.json()
    if item.get("status") == "deleted" or (item.get("labels") or {}).get(DEPLOYMENT_LABEL) not in emails:
        return
    response = await client.delete(url, headers=_headers(tools.valves), timeout=30)
    if response.status_code not in (404, 409):
        response.raise_for_status()
    for _ in range(60):
        current = await client.get(url, headers=_headers(tools.valves), timeout=30)
        if current.status_code == 404:
            return
        current.raise_for_status()
        if current.json().get("status") == "deleted":
            return
        await asyncio.sleep(1)
    raise AssertionError(f"Sandbox {sandbox_id} did not finish deletion")


async def _delete_test_sandboxes(tools: Tools, emails=(TEST_EMAIL, EGRESS_EMAIL)):
    """Clean up every sandbox for the isolated test identities."""
    async with httpx.AsyncClient(headers=_headers(tools.valves)) as client:
        matches = await labelled_sandboxes(client, DEPLOYMENT_LABEL, list(emails),
                                          api_url=tools.valves.daytona_api_url)
        for sandbox in matches:
            await _delete_test_sandbox(tools, client, sandbox["id"], emails)


async def main():
    if not API_KEY:
        print("Error: DAYTONA_API_KEY is not set.")
        return 2

    tools = Tools()
    tools.valves.daytona_api_key = API_KEY
    tools.valves.deployment_label = DEPLOYMENT_LABEL
    tools.valves.sandbox_image = os.environ.get("LATHE_TEST_IMAGE", "")
    tools.valves.sandbox_region = os.environ.get("LATHE_TEST_REGION", "")
    # Lathe never deletes; a test sandbox deletes itself even if cleanup dies.
    tools.valves.sandbox_create_overrides = json.dumps({"lifecycle_policy": {
        "idle_expiry_seconds": 900, "on_idle_timeout": "delete",
        "timeout_seconds": 1800, "on_timeout": "delete"}})

    user = {"email": TEST_EMAIL, "id": "lathe-integration", "name": "Lathe Integration"}
    chat_id = f"integration-{uuid.uuid4()}"
    ctx = {
        "__user__": user,
        "__chat_id__": chat_id,
        "__event_emitter__": emitter,
    }
    canary = f"LATHE_{uuid.uuid4().hex}"
    test_file = f"{WORKSPACE}/contract-{uuid.uuid4().hex}.txt"
    results = Results()
    started = time.monotonic()
    cleanup_failed = False

    await _delete_test_sandboxes(tools)

    async def core_tool_roundtrip():
        output = await tools.bash("printf 'sandbox-ready'", **ctx)
        require("sandbox-ready" in output, output)

        output = await tools.write(test_file, f"alpha\n{canary}\nomega\n", **ctx)
        require("Wrote" in output, output)
        output = await tools.read(test_file, start=2, stop=3, **ctx)
        require(canary in output and "alpha" not in output, output)
        output = await tools.edit(test_file, "omega", "OMEGA", **ctx)
        require("Replaced 1" in output, output)

        glob_output, grep_output = await asyncio.gather(
            tools.glob("contract-*.txt", **ctx),
            tools.grep(canary, files="contract-*.txt", **ctx),
        )
        require(test_file in glob_output, glob_output)
        require(canary in grep_output and test_file in grep_output, grep_output)

    async def works_without_public_internet():
        # lathe:works-without-public-internet. A second, disposable sandbox
        # with all egress blocked (Daytona v2 network_policy, which also stops
        # DNS from resolving any name). The test image ships ripgrep, so grep
        # needs no download.
        offline = Tools()
        offline.valves = tools.Valves(**tools.valves.model_dump())
        overrides = json.loads(tools.valves.sandbox_create_overrides)
        offline.valves.sandbox_create_overrides = json.dumps(
            {**overrides, "network_policy": {"block_all": True}})
        octx = {
            "__user__": {"email": EGRESS_EMAIL, "id": "lathe-integration-egress", "name": "Lathe Egress"},
            "__chat_id__": f"egress-{uuid.uuid4()}",
            "__event_emitter__": emitter,
        }
        output = await offline.bash("printf 'offline-ready'", **octx)
        require("offline-ready" in output, output)
        async with httpx.AsyncClient() as client:
            for _ in range(30):  # search lags a fresh create
                sandbox = await _find_sandbox(offline.valves, EGRESS_EMAIL, client)
                if sandbox:
                    break
                await asyncio.sleep(1)
            require(sandbox is not None, "egress sandbox not found by its label")
            sandbox_id = sandbox["id"]
            try:
                # The per-ID policy record, not the create request, shows enforcement.
                for _ in range(30):
                    response = await client.get(_api(offline.valves, f"/sandboxes/{sandbox_id}/network-policy"),
                                                headers=_headers(offline.valves), timeout=30)
                    response.raise_for_status()
                    policy = response.json()
                    if policy.get("status") == "applied":
                        break
                    await asyncio.sleep(1)
                require(policy.get("status") == "applied" and (policy.get("applied") or {}).get("block_all") is True,
                        f"egress block not applied: {policy}")

                path = f"{WORKSPACE}/offline-{uuid.uuid4().hex}.txt"
                marker = f"OFFLINE_{uuid.uuid4().hex}"
                output = await offline.write(path, f"alpha\n{marker}\nomega\n", **octx)
                require("Wrote" in output, output)
                output = await offline.edit(path, "omega", "OMEGA", **octx)
                require("Replaced 1" in output, output)
                output = await offline.read(path, **octx)
                require(marker in output and "OMEGA" in output, output)
                output = await offline.glob("offline-*.txt", **octx)
                require(path in output, output)
                output = await offline.grep(marker, files="offline-*.txt", **octx)
                require(marker in output and path in output, output)
                output = await offline.interpret("offline_value = 40", **octx)
                require(not output.startswith("Error:"), output)
                output = await offline.interpret("print(offline_value + 2)", **octx)
                require(output.rstrip().endswith("42"), output)

                # A blocked host is an ordinary failed command with curl's own
                # diagnostic: not a tool Error, and not an empty success.
                output = await offline.bash(
                    "curl -sS --max-time 15 -o /dev/null https://example.org/", **octx)
                code = re.search(r"Exit code: (\d+)", output)
                require(code is not None and code[1] != "0" and not output.startswith("Error:")
                        and "curl:" in output, output)
                print(f"  blocked curl: exit {code[1]}")
                output = await offline.lathe(manpage="egress", __user__=octx["__user__"])
                require(not output.startswith("Error:") and "egress" in output.lower(), output[:300])
            finally:
                # Delete by ID now: search lags a fresh create, and the main
                # sandbox does not need this one's resources.
                async with httpx.AsyncClient(headers=_headers(tools.valves)) as admin:
                    await _delete_test_sandbox(tools, admin, sandbox_id, (EGRESS_EMAIL,))

    neighbor = {}

    async def neighbor_toolbox(call):
        # Proxy authentication flaps after a cold boot (see
        # observe_after_cold_boot), intermittently for over 30 s, and can fail
        # again after first succeeding. A 401 comes from the proxy before the
        # sandbox sees the request, so retrying cannot run anything twice.
        started = time.monotonic()
        while True:
            try:
                result = await call()
                waited = time.monotonic() - started
                if waited >= 1:
                    print(f"  neighbor toolbox auth settled after {waited:.0f} s")
                return result
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code != 401 or time.monotonic() - started >= 120:
                    raise
            await asyncio.sleep(2)

    async def neighbor_execute(client, argv):
        return await neighbor_toolbox(lambda: _execute(
            tools.valves, neighbor["sandbox_id"], client, argv, timeout_ms=15000))

    async def neighbor_run(client, script):
        code, out, err = await neighbor_execute(client, ["bash", "-c", script])
        require(code == 0, f"neighbor command failed ({code}): {err or out}")
        return out

    async def neighbor_fingerprint(client):
        code, out, err = await neighbor_execute(client, ["python3", "-c", FINGERPRINT, neighbor["skill_dir"]])
        require(code == 0, err)
        return out.strip()

    async def neighbor_arrives_outside_lathe():
        # lathe:neighbors-share-sandbox. Another client of the same sandbox
        # (BayLeaf's OpenCode Web, a managed app) talks to Daytona's toolbox
        # directly: its processes, listener and shared skill never pass
        # through Lathe.
        token = uuid.uuid4().hex[:12]
        neighbor.update(
            token=token, marker=f"neighbor-{token}.marker",
            skill=f"neighbor-{token}", skill_dir=f"/home/daytona/.agents/skills/neighbor-{token}",
        )
        skill_text = (f"---\nname: neighbor-{token}\ndescription: Shared procedure written by a "
                      f"neighboring agent.\n---\n\n# Neighbor\n\nPortable steps only.\n")
        async with httpx.AsyncClient() as client:
            neighbor["sandbox_id"] = (await _find_sandbox(tools.valves, TEST_EMAIL, client))["id"]
            code, _, err = await neighbor_execute(client, [
                "python3", "-c",
                "import os,sys\nfor p, t in ((sys.argv[1], sys.argv[2]), (sys.argv[3], '')):\n"
                "    os.makedirs(os.path.dirname(p), exist_ok=True); open(p, 'w').write(t)",
                f"{neighbor['skill_dir']}/SKILL.md", skill_text, f"{NEIGHBOR_HOME}/{neighbor['marker']}",
            ])
            require(code == 0, err)
            neighbor["fingerprint"] = await neighbor_fingerprint(client)

            async def launch(argv, tag):
                async def post():
                    response = await client.post(_toolbox(tools.valves, neighbor["sandbox_id"], "/processes"),
                                                 headers=_headers(tools.valves),
                                                 json={"argv": argv, "tag": tag}, timeout=30)
                    response.raise_for_status()
                    return response.json()["id"]
                return await neighbor_toolbox(post)

            neighbor["processes"] = [
                await launch(["sh", "-c", f"echo $$ > {NEIGHBOR_HOME}/ticker.pid; "
                              f"while :; do date +%s > {NEIGHBOR_HOME}/tick; sleep 1; done"],
                             f"neighbor-ticker-{token}"),
                await launch(["python3", "-m", "http.server", str(NEIGHBOR_PORT), "--bind", "0.0.0.0",
                              "--directory", NEIGHBOR_HOME], f"neighbor-listener-{token}"),
            ]
            await neighbor_run(client, (
                f"for i in $(seq 1 40); do curl -fsS http://127.0.0.1:{NEIGHBOR_PORT}/ 2>/dev/null "
                f"| grep -q {neighbor['marker']} && test -s {NEIGHBOR_HOME}/ticker.pid && exit 0; "
                "sleep .25; done; exit 1"))
            neighbor["ticker_pid"] = (await neighbor_run(client, f"cat {NEIGHBOR_HOME}/ticker.pid")).strip()

        # The shared scope is discovered by onboard and by a fresh chat's
        # first-call orientation, from the neighbor's own path.
        skill_md = f"{neighbor['skill_dir']}/SKILL.md"
        output = await tools.onboard("", **ctx)
        require(f"**{neighbor['skill']}**" in output and skill_md in output, output[-3000:])
        output = await tools.bash("true", **{**ctx, "__chat_id__": f"neighbor-{uuid.uuid4()}"})
        require("[Sandbox orientation" in output and f"**{neighbor['skill']}**" in output
                and skill_md in output, output[-3000:])
        async with httpx.AsyncClient() as client:
            require(await neighbor_fingerprint(client) == neighbor["fingerprint"],
                    "Lathe changed the neighbor's skill directory during discovery")

    async def view_tool_roundtrip():
        import base64 as _b64

        png_file = f"{WORKSPACE}/contract-{uuid.uuid4().hex}.png"
        await tools.bash(f"printf '%s' '{PNG_B64}' | base64 -d > {png_file}", **ctx)

        output = await tools.view(png_file, **ctx)
        require(output.startswith("data:image/png;base64,"), output[:100])
        payload = _b64.b64decode(output.removeprefix("data:image/png;base64,"))
        require(payload.startswith(b"\x89PNG\r\n\x1a\n"), payload[:16])

        # Non-image content is rejected by content sniffing, not extension
        output = await tools.view(test_file, **ctx)
        require(output.startswith("Error:") and "not a PNG" in output, output[:200])

        # Missing file
        output = await tools.view(f"{WORKSPACE}/no-such-image.png", **ctx)
        require("not found" in output.lower(), output[:200])

        # First call in a fresh chat queues the auto-init snapshot, but the
        # image channel must stay byte-exact (defer_harness_messages).
        fresh = {**ctx, "__chat_id__": f"integration-{uuid.uuid4()}"}
        output = await tools.view(png_file, **fresh)
        require(output.startswith("data:image/png;base64,"), output[:120])

    async def onboarding_and_interpreter():
        project = f"{WORKSPACE}/onboard-contract"
        await tools.write(
            f"{project}/AGENTS.md",
            "# Contract instructions\nKeep the canary visible.\n",
            **ctx,
        )
        output = await tools.onboard(project, **ctx)
        require("Keep the canary visible" in output, output)

        output = await tools.interpret("contract_value = 40; print(contract_value)", **ctx)
        require("40" in output, output)
        output = await tools.interpret("print(contract_value + 2)", **ctx)
        require("42" in output, output)

    async def multiworker_interpreter():
        # Fresh OS processes load the actual toolkit, with no shared Python
        # registry. Secrets travel over stdin, never command-line arguments.
        worker_source = """
import asyncio, json, sys
from lathe import Tools
options = json.load(sys.stdin)
tools = Tools()
tools.valves = tools.Valves(**options['valves'])
async def main():
    result = await tools.interpret(options['code'], __user__=options['user'], __chat_id__=options['chat'])
    print(json.dumps(result))
asyncio.run(main())
"""
        async def worker(code, chat=chat_id):
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-c", worker_source,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            options = {"valves": tools.valves.model_dump(), "user": user, "chat": chat, "code": code}
            try:
                stdout, _stderr = await asyncio.wait_for(
                    process.communicate(json.dumps(options).encode()), timeout=180)
            except BaseException:
                if process.returncode is None:
                    process.kill()
                await process.wait()
                raise
            require(process.returncode == 0, "Independent toolkit process failed")
            return json.loads(stdout)

        output = await worker("crossworker_value = 35")
        require(not output.startswith("Error:"), output)
        output = await worker("crossworker_value += 1; print(crossworker_value)")
        require(output.rstrip().endswith("36"), output)
        output = await tools.interpret("print(crossworker_value)", **ctx)
        require(output.rstrip().endswith("36"), output)

        fresh_chat = f"race-{uuid.uuid4()}"
        outputs = await asyncio.gather(*[
            worker("race_value = globals().get('race_value', 0) + 1; print(race_value)", fresh_chat)
            for _ in range(2)
        ])
        # Orientation may precede either success or an Error result on each
        # fresh worker. Classify the actual numeric output, not its prefix.
        admitted = [o for o in outputs if o.rstrip().splitlines()[-1] in {"1", "2"}]
        require(bool(admitted), outputs)
        require(all(o in admitted or "Error:" in o and "is executing run" in o for o in outputs), outputs)
        output = await worker("print(race_value)", fresh_chat)
        require(output.rstrip().endswith(str(len(admitted))), output)
        print("  independent processes: continuity, reload, simultaneous first-use admission")

    async def background_completion_notice():
        output = await tools.bash(
            "sleep 2; printf 'background-finished'",
            foreground_seconds=0,
            **ctx,
        )
        require("Backgrounded" in output, output)

        # Observe through ordinary non-bash calls on the launching worker: its
        # poller marks the job ready, and the next tool call claims the notice.
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            output = await tools.read(test_file, **ctx)
            if "Background job completed" in output:
                break
            await asyncio.sleep(0.5)
        else:
            raise AssertionError("background completion notice never arrived on a read")
        require(output.count("Background job completed") == 1, output)
        require("background-finished" in output, output)
        took = re.search(r"\(took (\d+)s\)", output)
        require(took is not None and int(took.group(1)) >= 2, output)  # sandbox start to end, not 0
        output = await tools.read(test_file, **ctx)
        require("Background job completed" not in output, output)

    async def background_notice_claimed_once_across_workers():
        # A second Tools instance stands in for another OWUI worker. Whichever
        # claims first (this worker's poller or the other's bash), one report.
        other = Tools()
        other.valves = tools.valves
        marker = f"claimed-once-{uuid.uuid4().hex}"
        output = await tools.bash(f"sleep 3; printf '{marker}'", foreground_seconds=0, **ctx)
        require("Backgrounded" in output, output)
        await asyncio.sleep(6)
        reports = (await other.bash("true", **ctx)).count(marker)
        await asyncio.sleep(15)  # outlast the launching worker's next poll
        reports += (await tools.read(test_file, **ctx)).count(marker)
        require(reports == 1, f"expected one completion report, saw {reports}")

    async def bounded_command_retention():
        import re
        output = await tools.bash("python3 -c 'print(\"x\" * 1000000)'", **ctx)
        require(len(output.encode()) < 53 * 1024, "bash preview exceeded byte budget")
        match = re.search(r"Full output \([^)]+\): ([^\s\]]+)", output)
        require(match is not None, output[-2000:])
        full_log = match[1]
        await tools.bash("echo unrelated-chat", **{**ctx, "__chat_id__": "retention-other"})
        output = await tools.read(full_log, **ctx)
        require("Text preview truncated" in output and len(output.encode()) < 53 * 1024, output[-2000:])
        output = await tools.bash(f"wc -c < {full_log}; cat {full_log.rsplit('/', 1)[0]}/exit", **ctx)
        require("1000001" in output, output)

        output = await tools.bash(
            "nohup python3 -m http.server 8766 >/tmp/lathe-retention-http.log 2>&1 &",
            **ctx,
        )
        require("Exit code:" not in output, output)
        for index in range(20):
            output = await tools.bash(f"printf 'retention-{index}'", **ctx)
            require(f"retention-{index}" in output, output)

        async with httpx.AsyncClient() as client:
            sandbox_id = (await _find_sandbox(tools.valves, TEST_EMAIL, client))["id"]

            async def run(*argv):
                return await _execute(tools.valves, sandbox_id, client, list(argv), timeout_ms=10000)

            async def sidecars():
                code, out, err = await run("python3", "-c", (
                    "import json,os; root='/dev/shm/lathe/cmd'; "
                    "print(json.dumps({d: sorted(os.listdir(root+'/'+d)) for d in os.listdir(root)}))"))
                require(code == 0, err)
                return json.loads(out)

            retained = await sidecars()
            require(len(retained) >= 21, retained)
            require(all("log" in names and "exit" in names for names in retained.values()), retained)
            # A retained live job lists its surviving children in keep. A job
            # whose finishing call was interrupted (cold-boot proxy flaps) can
            # leave an empty keep until a later reap; that holds nothing live.
            holders = [d for d, names in retained.items() if "keep" in names]
            code, out, _ = await run("bash", "-c", "for d in " + " ".join(holders)
                                     + "; do printf '%s\\t%s\\t%s\\n' \"$d\" \"$(tr '\\n' ' ' < /dev/shm/lathe/cmd/$d/keep)\""
                                     + " \"$(cat /dev/shm/lathe/cmd/$d/command 2>/dev/null)\"; done")
            rows = [line.split("\t") for line in out.splitlines() if line]
            live = [row for row in rows if row[1].strip()]
            for row in rows:
                if not row[1].strip():
                    print(f"  cleanup pending (empty keep, nothing live): {row[2]}")
            require(len(live) == 1 and "8766" in live[0][2], f"expected the 8766 service as the one live job: {rows}")
            print(f"  measured: {len(retained)} retained results")

            code, _, err = await run("curl", "-fsS", "-o", "/dev/null", "http://127.0.0.1:8766")
            require(code == 0, f"retained HTTP service was killed: {err}")
            await run("bash", "-c", "pkill -f '[h]ttp.server 8766'; sleep 1")
            await tools.bash("true", **ctx)
            retained = await sidecars()
            require(not any("keep" in names for names in retained.values()),
                    f"exited service was not released: {retained}")
            code, _, err = await run("python3", "-c", (
                "import os,time; root='/dev/shm/lathe/cmd'; "
                "[(os.utime(root+'/'+d+'/exit', (time.time()-86401, time.time()-86401))) "
                "for d in os.listdir(root) if os.path.isfile(root+'/'+d+'/exit')]"))
            require(code == 0, err)
        await tools.bash("echo expire-old-results", **ctx)
        output = await tools.read(full_log, **ctx)
        require(output.startswith("Error:") and "File not found" in output, output)

    async def expose_contract():
        import re
        await tools.bash(
            "nohup python3 -m http.server 8765 >/tmp/lathe-http.log 2>&1 &",
            **ctx,
        )
        output = await tools.expose("http:8765", "public", __event_call__=confirmed, **ctx)
        require("Service URL" in output and "bearer credential" in output, "Direct preview result missing expected access description")
        match = re.search(r'https://\S+', output)
        require(match is not None, "Direct preview URL missing")
        try:
            async with httpx.AsyncClient() as client:
                response = await client.get(match.group(), headers={"X-Daytona-Skip-Preview-Warning":"true"}, timeout=20)
                require(response.status_code == 200, "Signed preview did not reach the test service")
        except Exception:
            raise AssertionError("Direct signed-preview reachability failed") from None

    async def neighbor_listener_stays_unexposed():
        # lathe:neighbors-share-sandbox. Exposing Lathe's own port 8765 must
        # neither publish nor stop the neighbor's listener. The desktop-port
        # conflict in computer_roundtrip covers a listener on Lathe's own port.
        from urllib.parse import urlsplit, urlunsplit

        output = await tools.expose("http:8765", "public", __event_call__=confirmed, **ctx)
        match = re.search(r"https://\S+", output)
        require(match is not None and str(NEIGHBOR_PORT) not in output, output)
        async with httpx.AsyncClient() as client:
            skip = {"X-Daytona-Skip-Preview-Warning": "true"}
            response = await client.get(match.group(), headers=skip, timeout=20)
            require(response.status_code == 200 and neighbor["marker"] not in response.text,
                    f"Lathe's preview did not serve Lathe's port: HTTP {response.status_code}")
            # A link holder who edits the port in the hostname still cannot
            # reach the neighbor: the signed credential is per port.
            parts = urlsplit(match.group())
            if "8765" in parts.netloc:
                edited = urlunsplit(parts._replace(netloc=parts.netloc.replace("8765", str(NEIGHBOR_PORT), 1)))
                response = await client.get(edited, headers=skip, timeout=20)
                require(neighbor["marker"] not in response.text,
                        f"edited preview reached the neighbor: HTTP {response.status_code}")
                print(f"  edited preview hostname: HTTP {response.status_code}, neighbor unreachable")
            await neighbor_run(client, f"curl -fsS http://127.0.0.1:{NEIGHBOR_PORT}/ | grep -q {neighbor['marker']}")

    async def computer_roundtrip():
        import base64

        output = await tools.poke("start", **ctx)
        require(not output.startswith("Error:"), output)
        for _ in range(30):
            output = await tools.peek("status", **ctx)
            if "Desktop is active." in output:
                break
            await asyncio.sleep(1)
        else:
            raise AssertionError(f"Desktop did not become active: {output}")

        for command in ("display.info", "display.windows", "mouse.position"):
            output = await tools.peek(command, **ctx)
            require(not output.startswith("Error:"), output)
        for command, args in [
            ("screenshot", {}),
            ("screenshot", {"region": {"x": 0, "y": 0, "width": 100, "height": 80}}),
            ("screenshot.compressed", {"format": "jpeg", "quality": 50}),
            ("screenshot.compressed", {"region": {"x": 0, "y": 0, "width": 100, "height": 80}, "format": "png"}),
        ]:
            output = await tools.peek(command, args, **ctx)
            require(output.startswith("data:image/"), output[:200])
            require(len(base64.b64decode(output.split(",", 1)[1], validate=True)) > 100, "Empty screenshot")

        # A real page consumes keyboard events; read its state separately, not
        # the input acknowledgement or a canary echoed in a tool argument.
        page = f"{WORKSPACE}/desktop-input.html"
        await tools.write(page, "<!doctype html><title>LatheInput</title><input id=i autofocus>"
                          "<button onclick=\"document.title='invoked'\">Greet</button>", **ctx)
        output = await tools.poke("page.open", {"url": f"file://{page}"}, **ctx)
        require("LatheInput" in output, output)
        windows = await tools.peek("display.windows", **ctx)
        require("LatheInput" in windows, windows)
        output = await tools.poke("page.click", {"selector": "#i"}, **ctx)
        require(not output.startswith("Error:"), output)
        output = await tools.poke("keyboard.type", {"text": canary}, **ctx)
        require("Input delivered" in output, output)
        for _ in range(20):
            output = await tools.poke("page.eval", {"js": "document.getElementById('i').value.length"}, **ctx)
            if str(len(canary)) in output:
                break
            await asyncio.sleep(0.5)
        else:
            raise AssertionError(f"keyboard input did not reach the page: {output}")

        # Page contents reach AT-SPI only with Lathe's browser launch settings.
        for _ in range(20):
            output = await tools.peek("accessibility.find", {"scope": "all", "name": "Greet", "role": "button"}, **ctx)
            node = re.search(r'"id":"([^"]+)"', output)
            if node:
                break
            await asyncio.sleep(0.5)
        else:
            raise AssertionError(f"browser is missing from the accessibility tree: {output}")
        await tools.poke("accessibility.invoke", {"id": node[1]}, **ctx)
        output = await tools.peek("page.wait", {"text": "unused", "timeout": 1}, **ctx)
        require("invoked" in output, output)

        output = await tools.peek("accessibility.tree", {"maxDepth": 1}, **ctx)
        require(not output.startswith("Error:"), output)

        # An unrelated loopback listener must not be exposed or stopped.
        output = await tools.bash(
            "nohup python3 -m http.server 6080 --bind 127.0.0.1 >/tmp/lathe-vnc-conflict.log 2>&1 & "
            "echo $! > /tmp/lathe-vnc-conflict.pid; "
            "for i in $(seq 1 20); do curl -fsS -o /dev/null http://127.0.0.1:6080 && exit 0; sleep .25; done; exit 1",
            **ctx)
        require("Exit code:" not in output, output)
        output = await tools.expose("vnc", "private", **ctx)
        require("port 6080 does not serve the noVNC bridge" in output and "Service URL:" not in output, output)
        output = await tools.bash(
            "curl -fsS -o /dev/null http://127.0.0.1:6080 && kill \"$(cat /tmp/lathe-vnc-conflict.pid)\"",
            **ctx)
        require("Exit code:" not in output, output)

        # Explicitly public only on this disposable test desktop, with no login.
        output = await tools.expose("vnc", "public", __event_call__=confirmed, **ctx)
        match = re.search(r'https://\S+', output)
        require(match is not None, "VNC preview URL missing")
        async with httpx.AsyncClient() as client:
            response = await client.get(match.group(), headers={"X-Daytona-Skip-Preview-Warning": "true"}, timeout=20)
            require(response.status_code == 200 and "noVNC" in response.text, "VNC landing page unreachable")
            # A real WebSocket handshake qualifies the signed-preview transport;
            # cookie authentication for private wrappers needs browser testing.
            from urllib.parse import urlsplit, urlunsplit
            parts = urlsplit(match.group())
            socket_url = urlunsplit(parts._replace(path="/websockify"))
            async with client.stream("GET", socket_url, headers={
                "Origin": f"{parts.scheme}://{parts.netloc}",
                "Connection": "Upgrade", "Upgrade": "websocket",
                "Sec-WebSocket-Version": "13", "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(),
                "Sec-WebSocket-Protocol": "binary", "X-Daytona-Skip-Preview-Warning": "true",
            }, timeout=20) as response:
                require(response.status_code == 101, "VNC WebSocket upgrade failed")
        output = await tools.poke("stop", **ctx)
        require(not output.startswith("Error:"), output)

    async def browser_roundtrip():
        import re
        from urllib.parse import urlsplit

        # After the sandbox restart above every display process is down (Daytona
        # lists no processes). Input after an in-plugin stop/start cycle
        # crashes Daytona's computer-use service, so this follows a sandbox wake.
        # peek must not start the desktop; poke must.
        output = await tools.peek("status", **ctx)
        require("Desktop is down:" in output, output)
        output = await tools.peek("mouse.position", **ctx)
        require(output.startswith("Error:") and "desktop is down" in output, output)
        output = await tools.poke("page.open", {"url": "https://example.org/"}, **ctx)
        require("started" in output and "Example Domain" in output, output)
        output = await tools.peek("status", **ctx)
        require("Desktop is active." in output, output)
        output = await tools.peek("page.text", **ctx)
        require("untrusted page text" in output and "documentation" in output, output)
        def hosts(text):
            return {urlsplit(u).hostname for u in re.findall(r"https?://\S+", text)}

        output = await tools.poke("page.click", {"text": "Learn more"}, **ctx)
        require(hosts(output) & {"iana.org", "www.iana.org"}, output)
        output = await tools.peek("page.list", **ctx)
        require(hosts(output) & {"iana.org", "www.iana.org"}, output)

        # Local pages: the form proves page.type reaches the page as trusted
        # input; localhost vs 127.0.0.1 makes the fetch cross-origin (no CORS).
        site = f"{WORKSPACE}/browser-site"
        await tools.write(f"{site}/form.html", (
            "<title>Lathe form</title><form><input id=q value=old><input id=ro value=fixed readonly>"
            "<button>Go</button></form>"
            "<p id=out></p><script>document.forms[0].onsubmit = e => { e.preventDefault(); "
            "document.getElementById('out').textContent = 'submitted:' + "
            "document.getElementById('q').value.length + ':' + e.isTrusted; };</script>"), **ctx)
        output = await tools.bash(f"cd {site} && nohup python3 -m http.server 8767 >/tmp/lathe-browser-http.log 2>&1 &", **ctx)
        require("Exit code:" not in output, output)
        output = await tools.poke("page.open", {"url": "http://127.0.0.1:8767/form.html", "newTab": True}, **ctx)
        require("Lathe form" in output, output)
        tab = re.search(r"Tab ([0-9A-F]{8})", output)[1]
        # A read-only field takes focus but no text: rejected before any input.
        output = await tools.poke("page.type", {"selector": "#ro", "text": "x", "submit": True, "tab": tab}, **ctx)
        require(output.startswith("Error:") and "read-only" in output, output)
        output = await tools.poke("page.eval", {"js": "document.getElementById('out').textContent === ''", "tab": tab}, **ctx)
        require("true" in output, output)
        output = await tools.poke("page.type", {"selector": "#q", "text": "typed value", "submit": True, "tab": tab}, **ctx)
        require("pressed Enter" in output and "typed value" not in output, output)
        output = await tools.peek("page.text", {"selector": "#out", "tab": tab}, **ctx)
        require("submitted:11:true" in output, output)
        output = await tools.poke("page.eval", {"js": "document.querySelectorAll('input').length + 40"}, **ctx)
        require("42" in output, output)

        # Ambiguity must not change app state. An exact title inside a clickable
        # ancestor must beat the unrelated "Hi" substring in Archived/History.
        await tools.write(f"{site}/clicks.html", (
            "<title>Click safety</title><button id=archive>Archived</button>"
            "<button id=history>History</button>"
            "<button id=session style='display:none'><span>Hi</span><span> online</span></button>"
            "<p id=out>untouched</p><script>document.addEventListener('click', e => {"
            "document.getElementById('out').textContent = (e.target.closest('button')?.id || 'other') + ':' + e.isTrusted;"
            "});</script>"), **ctx)
        output = await tools.poke("page.open", {"url": "http://127.0.0.1:8767/clicks.html", "newTab": True}, **ctx)
        require("Click safety" in output, output)
        safety_tab = re.search(r"Tab ([0-9A-F]{8})", output)[1]
        output = await tools.poke("page.click", {"text": "Hi", "tab": safety_tab}, **ctx)
        require(output.startswith("Error:") and "ambiguous click" in output and "no input sent" in output, output)
        output = await tools.peek("page.text", {"selector": "#out", "tab": safety_tab}, **ctx)
        require("untouched" in output, output)
        output = await tools.poke("page.eval", {"js": "document.getElementById('session').style.display = 'inline-block'",
                                              "tab": safety_tab}, **ctx)
        require(not output.startswith("Error:"), output)
        output = await tools.poke("page.click", {"text": "Hi", "tab": safety_tab}, **ctx)
        require("Clicked" in output, output)
        output = await tools.peek("page.text", {"selector": "#out", "tab": safety_tab}, **ctx)
        require("session:true" in output, output)
        output = await tools.poke("page.eval", {"js": (
            "document.body.insertAdjacentHTML('beforeend', "
            "'<div id=overlay style=\"position:fixed;inset:0;z-index:9999\">overlay</div>')"), "tab": safety_tab}, **ctx)
        require(not output.startswith("Error:"), output)
        output = await tools.poke("page.click", {"selector": "#session", "tab": safety_tab}, **ctx)
        require(output.startswith("Error:") and "no input sent" in output, output)
        output = await tools.peek("page.text", {"selector": "#out", "tab": safety_tab}, **ctx)
        require("session:true" in output, output)
        output = await tools.poke("page.eval", {"js": (
            "document.getElementById('overlay').remove(); document.body.insertAdjacentHTML('beforeend', "
            "'<div role=button style=\"position:relative;width:200px;height:100px\">"
            "<span>Nested title</span><button id=delete style=\"position:absolute;left:50%;top:50%;"
            "transform:translate(-50%,-50%)\">Delete</button></div>')"), "tab": safety_tab}, **ctx)
        require(not output.startswith("Error:"), output)
        output = await tools.poke("page.click", {"text": "Nested title", "tab": safety_tab}, **ctx)
        require(output.startswith("Error:") and "no input sent" in output, output)
        output = await tools.peek("page.text", {"selector": "#out", "tab": safety_tab}, **ctx)
        require("session:true" in output, output)

        rendered = f"{site}/doc.pdf"
        # No url or format: an HTML page is rendered by the .pdf extension.
        output = await tools.poke("page.save", {"path": rendered, "tab": tab}, **ctx)
        require("Saved" in output and "application/pdf" in output, output)
        fetched = f"{WORKSPACE}/fetched.pdf"
        output = await tools.poke("page.save", {"path": fetched, "url": "http://localhost:8767/doc.pdf"}, **ctx)
        require("Saved" in output, output)
        output = await tools.bash(f"head -c 5 {fetched}; echo; cmp {rendered} {fetched} && echo identical", **ctx)
        require("%PDF-" in output and "identical" in output, output)
        # Same origin: the streamed in-page fetch, not the cross-origin fallback.
        same = f"{WORKSPACE}/same-origin.pdf"
        output = await tools.poke("page.save", {"path": same, "url": "http://127.0.0.1:8767/doc.pdf"}, **ctx)
        require("Saved" in output, output)
        output = await tools.bash(f"cmp {rendered} {same} && echo identical", **ctx)
        require("identical" in output, output)
        # A tab showing a PDF saves the served bytes, not a print of the viewer.
        output = await tools.poke("page.open", {"url": "http://127.0.0.1:8767/doc.pdf", "newTab": True}, **ctx)
        require("Error:" not in output, output)
        viewed = f"{WORKSPACE}/viewed.pdf"
        output = await tools.poke("page.save", {"path": viewed}, **ctx)
        require("original bytes" in output, output)
        output = await tools.bash(f"cmp {rendered} {viewed} && echo identical", **ctx)
        require("identical" in output, output)

        # page.wait polls for delayed content and times out as a normal result.
        # The cross-origin frame's reported SCREEN bounds must hit it via
        # desktop input; it reports trusted clicks to the parent by message.
        await tools.write(f"{site}/frame.html", (
            "<body style='margin:0;background:red'><script>document.body.onclick = e => "
            "parent.postMessage('frame-clicked:' + e.isTrusted, '*');</script></body>"), **ctx)
        await tools.write(f"{site}/host.html", (
            "<title>Frame host</title><body style='margin:0'><p id=out>waiting</p>"
            "<iframe src='http://localhost:8767/frame.html' style='position:absolute;left:100px;"
            "top:150px;width:300px;height:65px;border:0'></iframe><script>"
            "addEventListener('message', e => document.getElementById('out').textContent = e.data);"
            "setTimeout(() => document.body.insertAdjacentHTML('beforeend', '<p>delayed-ready</p>'), 3000);"
            "</script></body>"), **ctx)
        output = await tools.poke("page.open", {"url": "http://127.0.0.1:8767/host.html"}, **ctx)
        require("Frame host" in output, output)
        output = await tools.peek("page.wait", {"text": "delayed-ready", "timeout": 15}, **ctx)
        require("Condition met" in output, output)
        output = await tools.peek("page.wait", {"selector": "#never", "timeout": 2}, **ctx)
        require("Timed out after 2 s" in output and not output.startswith("Error:"), output)
        output = await tools.peek("page.text", **ctx)
        center = re.search(r"http://localhost:8767 .* center=\((\d+),(\d+)\)", output)
        require(center is not None, output)
        output = await tools.poke("mouse.click", {"x": int(center[1]), "y": int(center[2])}, **ctx)
        require("Input delivered" in output, output)
        output = await tools.peek("page.wait", {"text": "frame-clicked:true", "timeout": 5}, **ctx)
        require("Condition met" in output, output)
        await tools.bash("pkill -f '[h]ttp.server 8767'", **ctx)

    async def require_sandbox_state(expected):
        # Observed once (2026-11-28, neighbor processes running): Daytona's
        # per-ID record read "stopped" to Lathe, then "stopping" a moment
        # later. Tolerate a short transitional regression, but report it.
        started, seen = time.monotonic(), []
        async with httpx.AsyncClient() as client:
            while True:
                sandbox = await _find_sandbox(tools.valves, TEST_EMAIL, client)
                if sandbox["status"] == expected:
                    if seen:
                        print(f"  Daytona reported {seen} before {expected} "
                              f"({time.monotonic() - started:.0f} s after Lathe returned)")
                    return sandbox
                seen.append(sandbox["status"])
                require(sandbox["status"] in _SANDBOX_TRANSITIONS and time.monotonic() - started < 30,
                        f"Expected {expected}, got {seen}")
                await asyncio.sleep(1)

    async def everything_survives_pause():
        output = await tools.bash(
            "nohup sh -c 'while :; do date +%s > /tmp/tick; sleep 1; done' >/dev/null 2>&1 & echo $! > /tmp/ticker", **ctx)
        require("Exit code:" not in output, output)
        output = await tools.pause(__user__=user, __event_emitter__=emitter)
        require(output.startswith("Sandbox paused."), output)
        await require_sandbox_state("paused")
        output = await tools.bash("sleep 3; kill -0 $(cat /tmp/ticker) && echo ticking; cat /tmp/tick; date +%s", **ctx)
        require("woke from paused" in output and "ticking" in output, output)
        tick, now = map(int, output.split()[-2:])
        require(now - tick <= 2, f"process did not continue after resume: {tick} {now}")
        output = await tools.interpret("print(contract_value + 2)", **ctx)
        require(output.rstrip().endswith("42"), output)

    async def neighbor_survives_lathe_and_pause():
        # lathe:neighbors-share-sandbox. Since arriving, the neighbor has lived
        # through every Lathe tool (bash, write, read, glob, grep, interpret,
        # expose, peek/poke) and the pause and wake just above. Observed through
        # Daytona's per-ID process records and the neighbor's own files.
        async with httpx.AsyncClient() as client:
            for process_id in neighbor["processes"]:
                async def fetch(process_id=process_id):
                    response = await client.get(_toolbox(tools.valves, neighbor["sandbox_id"], f"/processes/{process_id}"),
                                                headers=_headers(tools.valves), timeout=15)
                    response.raise_for_status()
                    return response.json()
                record = await neighbor_toolbox(fetch)
                require(record.get("state") != "terminal", f"neighbor process ended: {record}")
            output = await neighbor_run(client, (
                f"kill -0 {neighbor['ticker_pid']} && echo alive || echo gone; cat {NEIGHBOR_HOME}/tick; date +%s; "
                f"cat {NEIGHBOR_HOME}/ticker.pid"))
            alive, tick, now, pid = output.split()
            require(alive == "alive" and pid == neighbor["ticker_pid"] and int(now) - int(tick) <= 3,
                    f"neighbor ticker stalled or replaced: {output}")
            await neighbor_run(client, f"curl -fsS http://127.0.0.1:{NEIGHBOR_PORT}/ | grep -q {neighbor['marker']}")
            # Not adopted: no Lathe command record claims the neighbor's process.
            output = await neighbor_run(client, (
                f"grep -lx {neighbor['ticker_pid']} /dev/shm/lathe/cmd/*/pid 2>/dev/null; true"))
            require(output.strip() == "", f"Lathe tracks the neighbor's process: {output}")
            require(await neighbor_fingerprint(client) == neighbor["fingerprint"],
                    "Lathe changed the neighbor's skill directory")

    async def neighbor_files_survive_stop():
        # lathe:neighbors-share-sandbox. Stop legitimately ends the neighbor's
        # processes; its files and shared skill must remain, unmodified and
        # still discovered.
        async with httpx.AsyncClient() as client:
            require(await neighbor_fingerprint(client) == neighbor["fingerprint"],
                    "the neighbor's skill directory changed across stop")
            await neighbor_run(client, f"test -f {NEIGHBOR_HOME}/{neighbor['marker']} && test -s {NEIGHBOR_HOME}/tick")
        output = await observe_after_cold_boot(tools.onboard, "")
        require(f"{neighbor['skill_dir']}/SKILL.md" in output, output[-3000:])

    async def observe_after_cold_boot(observe, *args):
        # Proxy authentication can briefly flap after Daytona reports Running.
        # Retry only read-only observations. The toolbox readiness probe can
        # turn the same proxy failure into Lathe's workspace preparation error.
        # Observed lasting over 30 s (2026-11-28); report the wait to measure it.
        started = time.monotonic()
        while True:
            output = await observe(*args, **ctx)
            proxy_auth_failed = 'API error: HTTP 401' in output and '"source":"DAYTONA_PROXY"' in output
            workspace_not_ready = output.startswith("Error:") and "workspace could not be prepared" in output
            waited = time.monotonic() - started
            if not (proxy_auth_failed or workspace_not_ready) or waited >= 120:
                if waited >= 5:
                    print(f"  cold-boot proxy auth settled after {waited:.0f} s")
                return output
            await asyncio.sleep(2)

    async def workspace_survives_stop():
        output = await tools.stop(__user__=user, __event_emitter__=emitter, __event_call__=confirmed)
        require(output.startswith("Sandbox stopped."), output)
        await require_sandbox_state("stopped")
        output = await observe_after_cold_boot(tools.read, test_file)
        require(canary in output and "OMEGA" in output, output)
        # Files and durable session history survive, but Python memory does not.
        reloaded = Tools()
        reloaded.valves = tools.Valves(**tools.valves.model_dump())
        # The proxy can still refuse requests seconds into a wake (#134); this
        # probe only prints, so repeating it after a refusal is harmless.
        started = time.monotonic()
        while True:
            output = await reloaded.interpret("print('contract_value' in globals())", **ctx)
            refused = "outcome may be unknown" in output and "401" in output
            if not refused or time.monotonic() - started >= 120:
                break
            await asyncio.sleep(2)
        if time.monotonic() - started >= 1:
            print(f"  interpreter probe waited {time.monotonic() - started:.0f} s for proxy auth")
        require("interpreter was reset" in output and output.rstrip().endswith("False"), output)

    async def stop_paused_keeps_sandbox_and_disk():
        output = await tools.bash("touch /dev/shm/lathe-stop-probe", **ctx)
        require(not output.startswith("Error:"), output)
        before = await require_sandbox_state("running")
        output = await tools.pause(__user__=user, __event_emitter__=emitter)
        require(output.startswith("Sandbox paused."), output)
        await require_sandbox_state("paused")
        output = await tools.stop(__user__=user, __event_emitter__=emitter, __event_call__=confirmed)
        require(output.startswith("Sandbox stopped."), output)
        after = await require_sandbox_state("stopped")
        for key in ("id", "cpu", "memory_mib", "disk_max_mib"):
            require(after[key] == before[key], f"Stop changed {key}")
        for key in ("idle_expiry_seconds", "on_idle_timeout", "timeout_seconds", "on_timeout", "wake_on_request"):
            require(after["lifecycle_policy"].get(key) == before["lifecycle_policy"].get(key),
                    f"Stop changed lifecycle policy setting {key}")
        output = await observe_after_cold_boot(tools.read, test_file)
        require(canary in output and "OMEGA" in output, output)
        output = await observe_after_cold_boot(
            tools.bash, "test ! -e /dev/shm/lathe-stop-probe && echo memory-cleared",
        )
        require(output.rstrip().endswith("memory-cleared"), output)

    async def disabled_auto_create_is_respected():
        output = await tools.destroy(
            __user__=user,
            __event_emitter__=emitter,
            __event_call__=confirmed,
        )
        require("Destroyed 1 sandbox" in output, output)
        tools.valves.auto_create_sandbox = False
        tools.valves.sandbox_missing_message = "CONTRACT_PROVISION_EXTERNALLY"
        try:
            output = await tools.bash("true", **ctx)
            require("CONTRACT_PROVISION_EXTERNALLY" in output, output)
        finally:
            tools.valves.auto_create_sandbox = True
            tools.valves.sandbox_missing_message = ""

    try:
        # These phases share one VM. Stop after a failed prerequisite rather
        # than reporting a cascade of failures against a broken fixture.
        for name, scenario in [
            ("core tool roundtrip", core_tool_roundtrip),
            ("core tools work with all egress blocked", works_without_public_internet),
            ("confirmed stop from paused keeps ID, disk and policy", stop_paused_keeps_sandbox_and_disk),
            ("neighbor process, listener and shared skill arrive outside Lathe", neighbor_arrives_outside_lathe),
            ("view tool roundtrip", view_tool_roundtrip),
            ("onboarding and persistent interpreter", onboarding_and_interpreter),
            ("independent toolkit workers share interpreter identity", multiworker_interpreter),
            ("bounded command retention", bounded_command_retention),
            ("background completion notice", background_completion_notice),
            ("background notice claimed once across workers", background_notice_claimed_once_across_workers),
            ("signed preview URL", expose_contract),
            ("neighbor listener stays unexposed beside a Lathe preview", neighbor_listener_stays_unexposed),
            ("desktop input, screenshots and VNC transport", computer_roundtrip),
            ("processes and interpreter survive sandbox pause", everything_survives_pause),
            ("neighbor processes survive Lathe tools, pause and wake", neighbor_survives_lathe_and_pause),
            ("ordinary workspace survives sandbox stop", workspace_survives_stop),
            ("neighbor files and shared skill survive stop", neighbor_files_survive_stop),
            ("browser page commands with desktop auto-start", browser_roundtrip),
            ("disabled auto-create policy", disabled_auto_create_is_respected),
        ]:
            if not await results.run(name, scenario):
                break
    finally:
        # Cleanup deletes only isolated test sandboxes, never existing volumes.
        try:
            await _delete_test_sandboxes(tools)
        except Exception as exc:
            cleanup_failed = True
            print(f"Cleanup failed: {exc}")

    elapsed = time.monotonic() - started
    print(f"\n{results.scenarios - results.failed}/{results.scenarios} scenarios passed in {elapsed:.1f}s")
    return 1 if results.failed or cleanup_failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
