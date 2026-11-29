"""Offline behavioral contracts. Run with `uv run pytest` (no credentials).

Exercise shipped code; replace only network/model boundaries. Each test owns
its files and state. Live Daytona and OWUI checks remain explicit scripts.
"""

import __future__
import importlib.abc
import asyncio
import base64
from contextlib import asynccontextmanager
import hashlib
from html.parser import HTMLParser
import inspect
import io
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
import textwrap
import time
from types import ModuleType, SimpleNamespace
import typing
from unittest.mock import AsyncMock

import httpx
import pytest

import lathe
from testing_support import EXPECTED_SCHEMA

USER = {"email": "owner@example.test", "id": "trusted-user"}
PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 8


def process(result="", exit_code=0):
    """A finished Daytona process with its first (complete) log page."""
    frames = [{"channel": "stdout", "data": result}] if result else []
    return {"id": "p1", "state": "terminal", "exitCode": exit_code, "logs": {"frames": frames, "eof": True}}


def argv_of(request):
    return json.loads(request.content)["argv"]


def launches_bash(request):
    return (request.method, request.url.path) == ("POST", "/sb/processes") and argv_of(request)[0] == "bash"


def run_launch(request, **kwargs):
    return subprocess.run(argv_of(request), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    attempts = []
    async def refuse(self, request):
        attempts.append(f"{request.method} {request.url}")
        raise AssertionError("offline suite attempted real HTTP")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", refuse)
    yield
    assert not attempts, attempts


@pytest.fixture
def transport():
    """Keep evidence of broken test boundaries even if production catches it."""
    violations = []

    def create(handler):
        async def guarded(request):
            try:
                response = handler(request)
                return await response if inspect.isawaitable(response) else response
            except httpx.HTTPError:
                raise  # Deliberately injected transport failures are valid stimuli.
            except Exception as exc:
                violations.append(f"{request.method} {request.url}: {type(exc).__name__}: {exc}")
                raise
        return httpx.MockTransport(guarded)

    yield create
    assert not violations, "Unexpected I/O or broken test responder:\n" + "\n".join(violations)


@pytest.fixture
def tools():
    t = lathe.Tools()
    t.valves.daytona_api_key = "test-key"
    t.valves.deployment_label = "test"
    t.valves.daytona_api_url = "https://api.test"
    t.valves.daytona_proxy_url = "https://proxy.test"
    return t


@pytest.fixture
def http(monkeypatch, transport):
    """Install a strict HTTP boundary, retaining real httpx response semantics."""
    constructor = httpx.AsyncClient

    def install(handler):
        def create(*args, **kwargs):
            kwargs["transport"] = transport(handler)
            return constructor(*args, **kwargs)
        monkeypatch.setattr(lathe, "httpx", SimpleNamespace(**{**vars(httpx), "AsyncClient": create}))

    return install


@pytest.fixture
def clock(monkeypatch):
    """Advance Lathe's polling clock without modifying asyncio for other code."""
    real_sleep = asyncio.sleep
    now = [0.0]

    async def sleep(seconds):
        now[0] += seconds
        await real_sleep(0)

    monkeypatch.setattr(lathe, "time", SimpleNamespace(**{
        **vars(lathe.time), "time": lambda: now[0], "monotonic": lambda: now[0]}))
    monkeypatch.setattr(lathe, "asyncio", SimpleNamespace(**{**vars(asyncio), "sleep": sleep}))
    return lambda: now[0]


@pytest.fixture
def sandbox(monkeypatch):
    """Bypass VM provisioning, retaining Tools dispatch and message delivery."""
    monkeypatch.setattr(lathe, "_ensure_sandbox", AsyncMock(return_value=("sb", None)))
    monkeypatch.setattr(lathe, "_ensure_chat_init", AsyncMock())


@pytest.fixture(params=[False, True], ids=["import", "owui-future-exec"])
def module(request, monkeypatch):
    if not request.param:
        return lathe
    # Real source, real factory: copied demonstrations of get_type_hints do
    # not protect against removing annotation resolution from production.
    module = ModuleType("lathe_loader_test")
    monkeypatch.setitem(sys.modules, module.__name__, module)
    source = Path(lathe.__file__).read_text()
    code = compile(source, lathe.__file__, "exec",
                   flags=__future__.annotations.compiler_flag, dont_inherit=True)
    exec(code, module.__dict__)
    return module


@pytest.mark.story("no-owui-storage-coupling", "upgrade-keeps-sandboxes")
async def test_loading_and_configuring_touch_neither_open_webui_nor_daytona(monkeypatch):
    # Installing or replacing the source (a fresh exec, as Open WebUI does on
    # upload) imports nothing from Open WebUI and contacts no sandbox; neither
    # do valve changes or reading the manual. Real HTTP is refused suite-wide.
    class NoOpenWebUI(importlib.abc.MetaPathFinder):
        def find_spec(self, name, path=None, target=None):
            if name == "open_webui" or name.startswith("open_webui."):
                raise ImportError(f"Lathe imported {name}")
            return None
    monkeypatch.setattr(sys, "meta_path", [NoOpenWebUI(), *sys.meta_path])
    for name in [m for m in sys.modules if m == "open_webui" or m.startswith("open_webui.")]:
        monkeypatch.delitem(sys.modules, name)
    fresh = ModuleType("lathe_upgrade_test")
    monkeypatch.setitem(sys.modules, fresh.__name__, fresh)
    exec(compile(Path(lathe.__file__).read_text(), lathe.__file__, "exec"), fresh.__dict__)
    replaced = fresh.Tools()
    replaced.valves.daytona_api_key, replaced.valves.deployment_label = "test-key", "test"
    replaced.valves.idle_pause_minutes = 5
    replaced.UserValves(env_vars='{"TOKEN":"x"}')
    assert "bash(" in await replaced.lathe()
    assert "version" in await replaced.lathe("version")


@pytest.mark.story("still-running-shown-on-return", "small-agent-copes")
def test_orientation_lists_what_is_still_running(tmp_path):
    # The real orientation script, run on this host against a fake /proc and
    # job sidecars: a returning agent learns what earlier work left running.
    ephemeral, proc = tmp_path / "lathe", tmp_path / "proc"
    def job(name, pid, command, finished=False):
        d = ephemeral / "cmd" / name
        d.mkdir(parents=True)
        (d / "pid").write_text(f"{pid}\n")
        (d / "command").write_text(command)
        if finished:
            (d / "exit").write_text("0")
    def process(pid, argv, *inodes):
        (proc / str(pid) / "fd").mkdir(parents=True)
        (proc / str(pid) / "cmdline").write_bytes(b"\0".join(a.encode() for a in argv) + b"\0")
        for fd, inode in enumerate(inodes):
            os.symlink(f"socket:[{inode}]", proc / str(pid) / "fd" / str(fd))
    process(101, ["bash"]) ; process(202, ["python3", "-m", "http.server", "8000"], "5001")
    process(303, ["node", "dev.js"], "5002"); process(404, ["/usr/bin/daytona", "daemon"], "5003")
    job("live", 101, "python3 -m http.server 8000 --bind 0.0.0.0")
    job("done", 101, "make all", finished=True)
    job("stale", 999, "sleep 600")  # pid gone: the sandbox was stopped since
    (proc / "net").mkdir()
    header = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    row = "   {n}: {addr}:{port:04X} 00000000:0000 {st} 00000000:00000000 00:00000000 00000000  1000 0 {inode} 1\n"
    (proc / "net" / "tcp").write_text(header
        + row.format(n=0, addr="00000000", port=8000, st="0A", inode=5001)
        + row.format(n=1, addr="0100007F", port=5173, st="0A", inode=5002)
        + row.format(n=2, addr="00000000", port=2280, st="0A", inode=5003)
        + row.format(n=3, addr="0100007F", port=40000, st="01", inode=5004)  # established, not listening
        + row.format(n=4, addr="00000000", port=22220, st="0A", inode=5005))  # root-owned: fds not visible
    script = lathe._build_snapshot_script(str(tmp_path / "work"), str(ephemeral), str(proc))
    out = subprocess.run([sys.executable, "-c", script], text=True, capture_output=True, timeout=30)
    assert out.returncode == 0, out.stderr
    rendered = lathe._render_context(out.stdout)
    running = rendered.split("# Still running in this sandbox", 1)[1].split("---", 1)[0]
    assert "CMD=live" in running and "python3 -m http.server 8000 --bind 0.0.0.0" in running
    assert "CMD=done" not in running and "CMD=stale" not in running
    assert "port 8000 (all interfaces): python3 -m http.server 8000" in running
    assert "port 5173 (loopback only): node dev.js" in running
    assert "2280" not in running and "40000" not in running and "22220" not in running
    assert "1 more listening ports belong to other users" in running
    # With nothing running, it says so rather than staying silent.
    empty = subprocess.run([sys.executable, "-c", lathe._build_snapshot_script(
        str(tmp_path / "work"), str(tmp_path / "none"), str(tmp_path / "noproc"))],
        text=True, capture_output=True, timeout=30)
    assert "No Lathe background jobs or listening services." in lathe._render_context(empty.stdout)


@pytest.mark.story("project-context-on-request", "small-agent-copes")
def test_onboarding_states_absent_instructions_and_skills(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    out = subprocess.run([sys.executable, "-c", lathe._build_onboard_script(str(tmp_path / "project"))],
                         text=True, capture_output=True, timeout=30, env={**os.environ})
    rendered = lathe._render_context(out.stdout)
    assert f"No AGENTS.md at {tmp_path / 'project' / 'AGENTS.md'}" in rendered
    assert "No skills found" in rendered
    (tmp_path / "project").mkdir()
    (tmp_path / "project" / "AGENTS.md").write_text("Use tabs.")
    out = subprocess.run([sys.executable, "-c", lathe._build_onboard_script(str(tmp_path / "project"))],
                         text=True, capture_output=True, timeout=30, env={**os.environ})
    rendered = lathe._render_context(out.stdout)
    assert "Use tabs." in rendered and "No AGENTS.md" not in rendered


@pytest.mark.story("schema-is-the-contract", "loads-as-owui-loads-it")
def test_tools_interface(module):
    methods = dict(inspect.getmembers(module.Tools(), inspect.ismethod))
    assert {n for n in methods if not n.startswith("_")} == set(EXPECTED_SCHEMA)
    types = {str: "string", int: "integer", bool: "boolean", list: "array", dict: "object"}
    for name, expected in EXPECTED_SCHEMA.items():
        method = methods[name]
        hints = typing.get_type_hints(method)
        params = inspect.signature(method).parameters
        actual = {}
        for key, param in params.items():
            if key.startswith("__"):
                continue
            hint = typing.get_origin(hints[key]) or hints[key]
            required = param.default is inspect.Parameter.empty
            actual[key] = (types[hint], required, None if required else param.default)
        assert actual == expected, name
        assert inspect.getdoc(method), name
        assert "__user__" in params and "__event_emitter__" in params
        if name not in {"lathe", "destroy", "pause", "stop"}:
            assert "__chat_id__" in params, name
    for name in ("destroy", "stop", "expose"):
        assert "__event_call__" in inspect.signature(methods[name]).parameters


@pytest.mark.parametrize("name,kwargs,location,expected,actual", [
    ("lathe", {"manpage": 7}, "manpage", "str", "int"),
    ("onboard", {"path": 7}, "path", "str", "int"),
    ("bash", {"command": 7}, "command", "str", "int"),
    ("bash", {"command": "true", "workdir": 7}, "workdir", "str", "int"),
    ("bash", {"command": "true", "foreground_seconds": True}, "foreground_seconds", "int", "bool"),
    ("read", {"path": 7}, "path", "str", "int"),
    ("read", {"path": "/x", "start": True}, "start", "int", "bool"),
    ("read", {"path": "/x", "stop": True}, "stop", "int", "bool"),
    ("write", {"path": 7, "content": "x"}, "path", "str", "int"),
    ("write", {"path": "/x", "content": 7}, "content", "str", "int"),
    ("edit", {"path": 7, "old_string": "a", "new_string": "b"}, "path", "str", "int"),
    ("edit", {"path": "/x", "old_string": 7, "new_string": "b"}, "old_string", "str", "int"),
    ("edit", {"path": "/x", "old_string": "a", "new_string": 7}, "new_string", "str", "int"),
    ("edit", {"path": "/x", "old_string": "a", "new_string": "b", "replace_all": 0}, "replace_all", "bool", "int"),
    ("glob", {"pattern": 7}, "pattern", "str", "int"),
    ("glob", {"pattern": "*", "max_lines": True}, "max_lines", "int", "bool"),
    ("grep", {"pattern": 7}, "pattern", "str", "int"),
    ("grep", {"pattern": "x", "files": 7}, "files", "str", "int"),
    ("grep", {"pattern": "x", "max_lines": True}, "max_lines", "int", "bool"),
    ("interpret", {"code": 7}, "code", "str", "int"),
    ("interpret", {"code": "1", "timeout": True}, "timeout", "int", "bool"),
    ("view", {"path": 7}, "path", "str", "int"),
    ("expose", {"target": 7, "access": "private"}, "target", "str", "int"),
    ("expose", {"target": "http:5000", "access": 7}, "access", "str", "int"),
    ("expose", {"target": "http:5000", "access": "private", "tag": 7}, "tag", "str", "int"),
    ("expose", {"target": "http:5000", "access": "public", "upstream_headers": []}, "upstream_headers", "dict[str, str]", "list"),
    ("expose", {"target": "http:5000", "access": "public", "upstream_headers": {7: "x"}}, "upstream_headers", "dict[str, str]", "int"),
    ("expose", {"target": "http:5000", "access": "public", "upstream_headers": {"Authorization": 7}}, "upstream_headers", "dict[str, str]", "int"),
    ("expose", {"target": "http:5000", "access": "public", "public_headers_acknowledged": 1}, "public_headers_acknowledged", "bool", "int"),
    ("expose", {"target": "http:5000", "access": "public", "public_headers_acknowledged": "true"}, "public_headers_acknowledged", "bool", "str"),
])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_bad_types_rejected_before_io(
    module, monkeypatch, name, kwargs, location, expected, actual,
):
    context = AsyncMock(side_effect=AssertionError("invalid input reached I/O"))
    monkeypatch.setattr(module, "_tool_context", context)
    result = await getattr(module.Tools(), name)(**kwargs)
    assert result == f"Error: parameter '{location}' expected type {expected}"
    assert "7" not in result
    context.assert_not_called()


@pytest.mark.parametrize("name,kwargs", [
    ("onboard", {"path": "/workspace"}),
    ("bash", {"command": "true", "workdir": "/workspace", "foreground_seconds": 0}),
    ("read", {"path": "/x", "start": 1, "stop": 0}),
    ("edit", {"path": "/x", "old_string": "a", "new_string": "b", "replace_all": False}),
    ("view", {"path": "/image"}),
    ("expose", {"target": "http:5000", "access": "private", "tag": "files"}),
])
@pytest.mark.story("schema-is-the-contract")
async def test_valid_types_pass_wrapper_boundary(module, monkeypatch, name, kwargs):
    context = AsyncMock(return_value="accepted")
    monkeypatch.setattr(module, "_tool_context", context)
    assert await getattr(module.Tools(), name)(**kwargs) == "accepted"
    context.assert_awaited_once()


@pytest.mark.story("schema-is-the-contract")
async def test_valid_lathe_string_passes_wrapper_boundary(module):
    assert "Lathe toolkit version:" in await module.Tools().lathe("version")


@pytest.mark.parametrize("kwargs", [
    {"upstream_headers": {"secret-key-canary": 7}},
    {"upstream_headers": {7: "secret-value-canary"}},
    {"upstream_headers": {"Authorization": ["secret-value-canary"]}},
])
@pytest.mark.story("misuse-refused-with-the-fix", "credentials-stay-server-side")
async def test_validation_never_renders_inputs_or_dictionary_key_locations(module, monkeypatch, kwargs):
    context = AsyncMock(side_effect=AssertionError("invalid input reached I/O"))
    monkeypatch.setattr(module, "_tool_context", context)
    result = await module.Tools().expose("http:5000", "private", **kwargs)
    assert result == "Error: parameter 'upstream_headers' expected type dict[str, str]"
    assert "secret" not in result and "Authorization" not in result
    context.assert_not_called()


@pytest.mark.parametrize("items", [("secret",), [7], [{"secret-key": False}]])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_factory_strictly_validates_nested_list_members(module, monkeypatch, items):
    async def core(items: list[dict[str, str]]) -> str:
        raise AssertionError("invalid input reached core")
    method = module._standard_tool(core, emit_start="Starting", emit_done="Done")
    context = AsyncMock(side_effect=AssertionError("invalid input reached I/O"))
    monkeypatch.setattr(module, "_tool_context", context)
    result = await method(module.Tools(), items)
    assert result == "Error: parameter 'items' expected type list[dict[str, str]]"
    context.assert_not_called()


@pytest.mark.parametrize("start", ["1", 1.0, None])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_strict_validation_does_not_coerce_json_scalars(module, monkeypatch, start):
    context = AsyncMock(side_effect=AssertionError("invalid input reached I/O"))
    monkeypatch.setattr(module, "_tool_context", context)
    assert await module.Tools().read("/x", start=start) == "Error: parameter 'start' expected type int"
    context.assert_not_called()


@pytest.mark.story("schema-is-the-contract")
async def test_strict_validation_accepts_python_builtin_subclasses(module, monkeypatch):
    class Offset(int):
        pass
    context = AsyncMock(return_value="accepted")
    monkeypatch.setattr(module, "_tool_context", context)
    assert await module.Tools().read("/x", start=Offset(1)) == "accepted"
    context.assert_awaited_once()


@pytest.mark.story("loads-as-owui-loads-it")
async def test_loaded_wrapper_dispatches_typed_arguments(module, monkeypatch, tmp_path):
    observed = []
    monkeypatch.setattr(module, "_ensure_sandbox", AsyncMock(return_value=("sb", None)))
    monkeypatch.setattr(module, "_ensure_chat_init", AsyncMock())

    async def execute(valves, sid, client, script, **kwargs):
        observed.append(script)
        return run_script(script)

    monkeypatch.setattr(module, "_run_sandbox_script", execute)
    path = tmp_path / "input.txt"
    path.write_text("first\nselected-line\nlast\n")
    result = await module.Tools().read(str(path), start=2, stop=3, __user__=USER)
    assert result.splitlines()[1:] == ["2: selected-line"]
    assert len(observed) == 1


def run_script(source, **kwargs):
    return subprocess.run([sys.executable, "-c", source], capture_output=True,
                          text=True, check=True, timeout=10, **kwargs).stdout.rstrip("\n")


def script_call(kind, function, *args):
    return run_script(getattr(lathe, f"_{kind}_SCRIPT") +
                      f"\nprint({function}({', '.join(repr(a) for a in args)}))")


@pytest.mark.parametrize("content", ["", "café\n世界\n", "it's a \\\"test\\\"\nlast"])
@pytest.mark.story("files-round-trip-exactly")
def test_write_roundtrip(tmp_path, content):
    path = tmp_path / "nested" / "it's a test.txt"
    for value in ("old content", content):
        result = script_call("WRITE", "write_file", str(path), value)
        assert not result.startswith("Error:")
        assert path.read_bytes() == value.encode()
        assert f"{len(value.encode())} bytes" in result


@pytest.mark.parametrize("start,stop,selected", [
    (1, 0, list(range(1, 11))), (3, 5, [3, 4]), (-3, 0, [8, 9, 10]),
    (-5, -3, [6, 7]), (-5, 9, [6, 7, 8]), (3, -3, [3, 4, 5, 6, 7]),
    (0, 3, [1, 2]), (5, 3, []), (50, 0, []),
])
@pytest.mark.story("files-round-trip-exactly")
def test_read_ranges(tmp_path, start, stop, selected):
    path = tmp_path / "lines.txt"
    path.write_text("".join(f"line{i}\n" for i in range(1, 11)))
    result = script_call("READ", "read_file", str(path), start, stop)
    assert result.splitlines()[1:] == [f"{i}: line{i}" for i in selected]


@pytest.mark.parametrize("old,new,all_,expected,error", [
    ("foo", "baz", False, "foo bar foo\n", True),
    ("absent", "baz", False, "foo bar foo\n", True),
    ("foo", "baz", True, "baz bar baz\n", False),
    ("bar", "it's\na test", False, "foo it's\na test foo\n", False),
])
@pytest.mark.story("edits-unambiguous")
def test_edit_is_unambiguous_or_non_destructive(tmp_path, old, new, all_, expected, error):
    path = tmp_path / "edit.txt"
    path.write_text("foo bar foo\n")
    result = script_call("EDIT", "edit_file", str(path), old, new, all_)
    assert result.startswith("Error:") == error
    assert path.read_text() == expected


@pytest.mark.story("reads-and-searches-bounded")
def test_read_limit_and_missing_file(tmp_path):
    path = tmp_path / "large.txt"
    assert script_call("READ", "read_file", str(path), 1, 0).startswith("Error:")
    assert script_call("EDIT", "edit_file", str(path), "x", "y", False).startswith("Error:")
    path.write_text("x\n" * 3000)
    assert len(script_call("READ", "read_file", str(path), 1, 0).splitlines()[1:]) == 2000


@pytest.mark.story("reads-and-searches-bounded")
def test_positive_read_streams_without_unbounded_read(tmp_path):
    path = tmp_path / "large.txt"
    path.write_text("".join(f"line{i}\n" for i in range(100_000)))
    source = lathe._READ_SCRIPT + f'''
import builtins
_real_open = builtins.open
class GuardedFile:
    def __init__(self, file): self.file = file
    def __enter__(self): return self
    def __exit__(self, *args): return self.file.__exit__(*args)
    def __iter__(self): return iter(self.file)
    def read(self, size=-1):
        if size < 0: raise AssertionError("unbounded read")
        return self.file.read(size)
    def readline(self, size=-1):
        if size < 0: raise AssertionError("unbounded readline")
        return self.file.readline(size)
def guarded_open(*args, **kwargs): return GuardedFile(_real_open(*args, **kwargs))
builtins.open = guarded_open
print(read_file({str(path)!r}, 50_000, 50_003))
'''
    result = run_script(source)
    assert "100000 lines total" in result
    assert result.splitlines()[1:] == [
        "50000: line49999", "50001: line50000", "50002: line50001"]


@pytest.fixture
def tree(tmp_path):
    files = {"a.py": "needle\n", "b.txt": "needle\n", "sub/c.py": "no hit\n"}
    files.update({f"sub/deep/{i}.py": "needle\nneedle\n" for i in range(10)})
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return tmp_path.resolve()


@pytest.mark.parametrize("kind", ["GLOB", "GREP"])
@pytest.mark.parametrize("budget", [1, 4, 100])
@pytest.mark.story("reads-and-searches-bounded")
def test_rg_search_bounds_and_concrete_evidence(tree, kind, budget):
    result = script_call(kind, "search", str(tree), None if kind == "GLOB" else "needle", "**/*.{py,txt}", budget)
    header, *body = result.splitlines()
    assert len(body) <= budget
    assert body
    assert ("limit reached" in header) == (budget < (13 if kind == "GLOB" else 22))
    for line in body:
        if kind == "GLOB":
            assert Path(line).is_file()
        else:
            path, number, text = line.rsplit(":", 2)
            assert text == Path(path).read_text().splitlines()[int(number) - 1]
            assert "needle" in text


@pytest.mark.parametrize("kind", ["GLOB", "GREP"])
@pytest.mark.story("search-uses-standard-grammar")
def test_rg_globs_use_standard_braces_and_relative_scope(tree, kind):
    def search(scope):
        return script_call(kind, "search", str(tree), None if kind == "GLOB" else "needle", scope, 100)
    assert str(tree / "a.py") in search("**/*.{py,txt}")
    assert str(tree / "b.txt") in search("**/*.{py,txt}")
    assert str(tree / "b.txt") not in search("**/*.py")
    assert search(str(tree / "*.py")).startswith("Error:")
    assert search("**/*.py,**/*.txt").startswith("0 results")


@pytest.mark.story("reads-and-searches-bounded", "search-uses-standard-grammar")
def test_rg_regex_errors_binary_and_large_output(tmp_path):
    root = tmp_path.resolve()
    (root / "binary").write_bytes(b"needle\0" * 1000)
    path = root / "large.txt"
    path.write_text("needle\n" * 50000 + "late marker\n")
    assert script_call("GREP", "search", str(root), "[", "**/*", 5).startswith("Error:")
    assert script_call("GREP", "search", str(root), "absent", "**/*", 5).startswith("0 results")
    result = script_call("GREP", "search", str(root), "needle", "**/*.txt", 5)
    assert len(result.splitlines()) == 6 and "limit reached" in result
    assert script_call("GREP", "search", str(root), "late marker", "**/*", 5).endswith(f"{path}:50001:late marker")
    path.write_text("needle" + "x" * 100000 + "\n")
    result = script_call("GREP", "search", str(root), "needle", "**/*", 5)
    assert len(result) < 1000 and "needle" in result


@pytest.mark.parametrize("fault", [None, "digest", "url", "member"])
@pytest.mark.story("first-call-just-works")
def test_rg_blank_sandbox_acquisition_is_verified_and_cached(tmp_path, monkeypatch, fault):
    # Execute the production bootstrap with an in-memory HTTPS fixture and a
    # real tar archive. No dependency on rg being installed in the test process.
    namespace = {}
    exec(lathe._SEARCH_SCRIPT, namespace)
    root = tmp_path / "lathe"
    original_path = namespace["Path"]
    namespace["Path"] = lambda value: root if value == "/tmp/lathe" else original_path(value)
    monkeypatch.setattr(namespace["shutil"], "which", lambda name: None)
    name = "ripgrep-99.1.2-x86_64-unknown-linux-musl"
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        payload = b"#!/bin/sh\necho rg-fixture\n"
        member = tarfile.TarInfo(name + "/rg")
        member.size = len(payload)
        if fault == "member":
            member.type = tarfile.SYMTYPE
            member.linkname = "/outside"
            member.size = 0
        tar.addfile(member, io.BytesIO(payload))
    data = archive.getvalue()
    url = f"https://github.com/BurntSushi/ripgrep/releases/download/99.1.2/{name}.tar.gz"
    release = {"tag_name": "99.1.2", "assets": [{
        "name": name + ".tar.gz", "browser_download_url": url if fault != "url" else "https://invalid.test/rg",
        "digest": "sha256:" + (hashlib.sha256(data).hexdigest() if fault != "digest" else "0" * 64),
    }]}
    calls = []
    def fetch(requested, timeout):
        calls.append(requested)
        assert timeout == 20
        if requested == "https://api.github.com/repos/BurntSushi/ripgrep/releases/latest":
            return io.BytesIO(json.dumps(release).encode())
        assert requested == url
        return io.BytesIO(data)
    monkeypatch.setattr(namespace["urllib"].request, "urlopen", fetch)
    if fault:
        with pytest.raises(ValueError):
            namespace["_ripgrep"]()
        assert not (root / "rg").exists()
    else:
        binary = namespace["_ripgrep"]()
        assert subprocess.check_output([binary], text=True).strip() == "rg-fixture"
        assert namespace["_ripgrep"]() == binary
        assert len(calls) == 2

@pytest.mark.parametrize("name,kwargs", [
    ("read", {}), ("write", {"content": "x"}),
    ("edit", {"old_string": "x", "new_string": "y"}), ("view", {}),
])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_relative_file_path_never_reaches_http(tools, name, kwargs):
    result = await getattr(lathe, "_core_" + name)(tools.valves, "sb", None, path="relative", **kwargs)
    assert "absolute path" in result


@pytest.mark.parametrize("kind", ["glob", "grep"])
@pytest.mark.parametrize("budget,expected", [(0, 1), (999, 500)])
@pytest.mark.story("search-uses-standard-grammar")
async def test_search_core_executes_quoted_arguments_and_clamps(tools, tmp_path, transport, kind, budget, expected):
    (tmp_path / "a'quoted.txt").write_text("needle's marker\n" * 600)
    def handler(request):
        assert (request.method, request.url.path) == ("POST", "/sb/processes")
        source = argv_of(request)[2].replace("/home/daytona/workspace", str(tmp_path))
        return httpx.Response(200, json=process(run_script(source)))
    async with httpx.AsyncClient(transport=transport(handler)) as client:
        kwargs = {"pattern": "**/*.txt"} if kind == "glob" else {"pattern": "needle's marker", "files": "**/*.txt"}
        result = await getattr(lathe, "_core_" + kind)(tools.valves, "sb", client, max_lines=budget, **kwargs)
    assert len(result.splitlines()[1:]) == (1 if kind == "glob" else expected)
    assert str(tmp_path / "a'quoted.txt") in result


@pytest.mark.story("files-round-trip-exactly")
async def test_file_core_http_roundtrip(tools, tmp_path, transport):
    # Execute the actual HTTP command locally: covers quoting and argument
    # assembly as well as real disk effects, rather than echoing canned text.
    def handler(request):
        assert (request.method, request.url.path) == ("POST", "/sb/processes")
        assert request.headers["authorization"] == "Bearer test-key"
        command = argv_of(request)
        assert command[:2] == ["python3", "-c"]
        result = run_script(command[2])
        return httpx.Response(200, json=process(result))
    path = str(tmp_path / "it's a file.txt")
    async with httpx.AsyncClient(transport=transport(handler)) as client:
        await lathe._core_write(tools.valves, "sb", client, path=path, content="alpha\ncafé\n")
        await lathe._core_edit(tools.valves, "sb", client, path=path, old_string="café", new_string="世界")
        result = await lathe._core_read(tools.valves, "sb", client, path=path, start=2, stop=3)
    assert result.splitlines()[1:] == ["2: 世界"]
    assert Path(path).read_text() == "alpha\n世界\n"


@pytest.mark.parametrize("raw", ["invalid", "[]", '{"BAD-KEY":"x"}', '{"A":1}'])
@pytest.mark.story("misuse-refused-with-the-fix")
def test_invalid_environment_rejected(raw):
    with pytest.raises(ValueError):
        lathe._parse_env_vars(raw)


@pytest.mark.parametrize("key", ["name", "labels", "volumes"])
@pytest.mark.story("creation-cannot-steal-identity")
def test_create_overrides_cannot_replace_identity(key):
    with pytest.raises(ValueError, match=key):
        lathe._parse_create_overrides(json.dumps({key: "override"}))
    assert lathe._parse_create_overrides('{"cpu":2}') == {"cpu": 2}


@pytest.mark.parametrize("command", [
    'printf "%s" "$SECRET"; false; printf " after"',  # a failure does not stop the script
    'printf "%s" "$SECRET"; false | true',             # no pipefail
    'printf "%s" "$SECRET"; true; false',              # the last command's status wins
    'printf "%s" "$SECRET"; exit 3',
    'set -euo pipefail; printf "%s" "$SECRET"; false; printf " not reached"',  # opt in
])
@pytest.mark.story("failure-never-looks-like-success", "secrets-are-agent-visible", "commands-run-as-written")
def test_bash_script_runs_like_plain_bash_and_preserves_environment(tmp_path, command):
    # Agents trained in other harnesses expect `bash -c` semantics; plain bash
    # is the oracle for both the exit status and the output.
    value = "it's $HOME `whoami`\n世界"
    pairs = lathe._parse_env_vars(json.dumps({"SECRET": value}))
    script = lathe._build_bash_script(
        command, pairs,
        str(tmp_path / "pid"), str(tmp_path / "log"), str(tmp_path / "keep"),
        str(tmp_path / "lease"))
    script_path = tmp_path / "wrapper"
    script_path.write_text(script)
    result = subprocess.run(["bash", str(script_path)], text=True, capture_output=True, timeout=10)
    expected = subprocess.run(["bash", "-c", command], text=True, capture_output=True, timeout=10,
                              env={**os.environ, "SECRET": value})
    assert (result.returncode, result.stdout) == (expected.returncode, expected.stdout)
    assert (tmp_path / "log").read_text() == expected.stdout
    assert not script_path.exists()
    assert (tmp_path / "keep").read_text() == ""
    assert (tmp_path / "lease").is_file()
    # macOS ships Bash 3 (no BASHPID); Linux sidecar PIDs are a live-suite concern.


@pytest.mark.story("sandbox-side-records-bounded")
async def test_completed_bash_retention_is_bounded(tools, monkeypatch, tmp_path, transport):
    root = tmp_path / "lathe"
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(root))
    command_root = root / "cmd"
    command_root.mkdir(parents=True)
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    original_reap_builder = lathe._build_bash_reap_script
    monkeypatch.setattr(
        lathe, "_build_bash_reap_script",
        lambda preserve_log_for=None, release_lease_for=None, **claim: original_reap_builder(
            preserve_log_for, release_lease_for, str(proc_root), **claim,
        ),
    )

    def sidecar(command_id, *, pid="", spill=False, lease=False):
        directory = command_root / command_id
        directory.mkdir()
        (directory / "exit").write_text("0\n")
        (directory / "keep").write_text(pid)
        (directory / "sh").write_text("export SECRET=plaintext\n")
        (directory / "log").write_text("command output\n")
        if spill:
            (directory / "spill").touch()
        if lease:
            (directory / "lease").touch()
        return directory

    ordinary = sidecar("ordinary")
    retained_pid = os.getpid()
    retained_start = "123456"
    retained_proc = proc_root / str(retained_pid)
    retained_proc.mkdir()
    retained_proc.joinpath("stat").write_text(
        f"{retained_pid} (test process) " + " ".join(
            ["S"] + ["0"] * 18 + [retained_start]
        )
    )
    retained = sidecar("retained", pid=f"{retained_pid}:{retained_start}\n")
    old_spill = sidecar("old-spill", spill=True)
    leased = sidecar("leased", lease=True)
    expired_failure = sidecar("expired-failure")
    expired = time.time() - 24 * 60 * 60 - 1
    os.utime(expired_failure / "exit", (expired, expired))
    delete_attempts = {}

    def handler(request):
        if (request.method, request.url.path) == ("POST", "/sb/processes"):
            command = argv_of(request)
            return httpx.Response(200, json=process(run_script(command[2])))
        assert (request.method, request.url.path) == ("DELETE", "/sb/files")
        path = Path(request.url.params["path"])
        delete_attempts[path.name] = delete_attempts.get(path.name, 0) + 1
        if delete_attempts[path.name] == 1 and path.name == "expired-failure":
            return httpx.Response(503)
        shutil.rmtree(path)
        return httpx.Response(204)

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        await lathe._reap_bash_commands(tools.valves, "sb", client)
        assert {p.name for p in ordinary.iterdir()} == {"exit", "log", "reap"}
        assert old_spill.exists()
        assert leased.exists()
        assert {p.name for p in retained.iterdir()} == {"keep", "log", "exit"}
        assert expired_failure.exists(), "failed cleanup must be retried"

        await lathe._reap_bash_commands(tools.valves, "sb", client)
        assert (ordinary / "log").read_text() == "command output\n"
        assert delete_attempts["expired-failure"] == 2
        assert not expired_failure.exists()

        current = sidecar("current")
        await lathe._reap_bash_commands(
            tools.valves, "sb", client, preserve_log_for="current",
        )
        assert {p.name for p in current.iterdir()} == {"log", "exit", "reap"}
        assert "plaintext" not in "".join(p.read_text() for p in current.iterdir())

        await lathe._reap_bash_commands(
            tools.valves, "sb", client, release_lease_for="leased",
        )
        assert (leased / "exit").read_text() == "0\n"

        # A reused PID with a different process start time is not retained.
        retained_proc.joinpath("stat").write_text(
            f"{retained_pid} (replacement) " + " ".join(
                ["S"] + ["0"] * 18 + ["999999"]
            )
        )
        await lathe._reap_bash_commands(tools.valves, "sb", client)
        assert (retained / "log").read_text() == "command output\n"

        await lathe._reap_bash_commands(tools.valves, "sb", client)
        assert (current / "log").read_text() == "command output\n"
        expired = time.time() - 24 * 60 * 60 - 1
        for directory in (current, ordinary, retained, old_spill, leased):
            os.utime(directory / "exit", (expired, expired))
        await lathe._reap_bash_commands(tools.valves, "sb", client)
        assert not list(command_root.iterdir())


@pytest.mark.parametrize("failure", [400, 503, "timeout", "missing-id"])
@pytest.mark.story("failure-never-looks-like-success")
async def test_bash_launch_failure_preserves_evidence_unless_rejected(tools, sandbox, http, failure):
    requests = []

    def handler(request):
        requests.append((request.method, request.url.path))
        if launches_bash(request):
            if failure == "timeout":
                raise httpx.ReadTimeout("response lost", request=request)
            if failure == "missing-id":
                return httpx.Response(201, json={})
            return httpx.Response(failure, text="launch failed")
        if (request.method, request.url.path) == ("POST", "/sb/processes"):
            return httpx.Response(201, json=process())
        if (request.method, request.url.path) == ("POST", "/sb/files/upload"):
            return httpx.Response(200)
        if request.method == "DELETE":
            return httpx.Response(204)
        pytest.fail(f"unexpected request: {request.method} {request.url.path}")

    http(handler)
    result = await tools.bash("true", __user__=USER)
    if failure == 400:
        assert result.startswith("API error: HTTP 400")
        assert ("DELETE", "/sb/files") in requests
    else:
        assert "outcome is unknown" in result and "Do not automatically rerun" in result
        assert "CMD=" in result and "/log" in result and "/exit" in result
        assert ("DELETE", "/sb/files") not in requests
    assert requests.count(("POST", "/sb/processes")) == 2


@pytest.mark.story("failure-never-looks-like-success")
async def test_signaled_bash_reports_failure_even_with_output(tools, sandbox, http, clock):
    def handler(request):
        if launches_bash(request):
            return httpx.Response(201, json={"id": "p1", "state": "running"})
        if request.url.path == "/sb/files/upload":
            return httpx.Response(200)
        if request.url.path == "/sb/processes/p1":
            return httpx.Response(200, json={"state": "terminal", "signal": "SIGKILL"})
        assert request.url.path == "/sb/processes"
        script = json.loads(request.content)["argv"][-1]
        data = json.dumps({"text": "partial output\n", "size": 15}) if "f.seek" in script and "lease" not in script else ""
        return httpx.Response(201, json=process(data))

    http(handler)
    result = await tools.bash("true", __user__=USER)
    assert result.startswith("Error:") and "SIGKILL" in result and "partial output" in result


@pytest.mark.parametrize("command,log_size", [
    ("python3 -c 'print(\"x\" * 1000000)'", 1000001),
    ("python3 -c 'import sys; sys.stdout.buffer.write(bytes([255]) * 20000)'", 20000),
    ("python3 -c 'print(\"[Backgrounded after\" * 4000)'", 76001),
])
@pytest.mark.story("long-work-backgrounds")
async def test_bash_large_log_survives_unrelated_chat(tools, sandbox, http, monkeypatch, tmp_path, clock, command, log_size):
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    for chat in ("a", "b"):
        tools._chat_state[chat] = {"init": True, "pending": []}
    exits = {}

    def handler(request):
        if request.method == "POST" and request.url.path == "/sb/files/upload":
            path = Path(request.url.params["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0])
            return httpx.Response(200)
        if launches_bash(request):
            exits[f"p{len(exits)}"] = run_launch(request, timeout=10).returncode
            return httpx.Response(201, json={"id": f"p{len(exits) - 1}", "state": "running"})
        if request.method == "POST" and request.url.path == "/sb/processes":
            return httpx.Response(201, json=process(run_script(argv_of(request)[2])))
        assert request.method == "GET", "unexpected cleanup"
        assert not request.url.path.endswith("/logs"), "unbounded log download"
        return httpx.Response(200, json={"state": "terminal", "exitCode": exits[request.url.path.rsplit("/", 1)[1]]})

    http(handler)
    events = []
    async def emit(event):
        events.append(event)
    output = await tools.bash(command, workdir=str(tmp_path),
                              __user__=USER, __chat_id__="a", __event_emitter__=emit)
    assert events[-1]["data"]["description"] == "Command complete"
    assert "Bounded tail preview" in output and len(output.encode()) < 53 * 1024
    log = next((tmp_path / "lathe" / "cmd").glob("*/log"))
    assert str(log) in output, "clipped previews must identify recoverable full output"
    await tools.bash("echo unrelated", workdir=str(tmp_path), __user__=USER, __chat_id__="b")
    preview = await tools.read(str(log), __user__=USER, __chat_id__="a")
    assert "Text preview truncated" in preview and len(preview.encode()) < 53 * 1024
    assert log.stat().st_size == log_size
    assert (log.parent / "exit").read_text().strip() == "0"
    emissions = []
    async def emit(event):
        emissions.append(event)
    tools._chat_state["a"]["pending"].extend(["workspace orientation", "background job finished"])
    failure = await tools.bash("echo failed; false", workdir=str(tmp_path), __user__=USER,
                               __chat_id__="a", __event_emitter__=emit)
    assert failure == "workspace orientation\n\nbackground job finished\n\nExit code: 1\nfailed\n"
    assert emissions[-1]["data"]["description"] == "Command complete"
    subsequent = await tools.bash("printf next", workdir=str(tmp_path), __user__=USER, __chat_id__="a")
    assert subsequent == "next"
    literal = await tools.bash("printf 'Error: expected output'", workdir=str(tmp_path),
                               __user__=USER, __chat_id__="a")
    assert literal == "Error: expected output"


@pytest.mark.parametrize("start,stop", [(1, 0), (-1, 0), (1, -1)])
@pytest.mark.story("reads-and-searches-bounded")
def test_read_oversized_line_has_explicit_byte_preview(tmp_path, start, stop):
    path = tmp_path / "huge.txt"
    path.write_text("é" * 500000 + "\nlast\n")
    result = run_script(lathe._READ_SCRIPT + f"\nprint(read_file({str(path)!r}, {start}, {stop}))")
    assert len(result.encode()) < 53 * 1024
    if start == -1:
        assert "2: last" in result
    else:
        assert "Text preview truncated" in result and str(path) in result


@pytest.mark.parametrize("newline", ["\r", "\r\n", "\n"])
@pytest.mark.parametrize("start,stop", [(2, 0), (-2, 0), (1, -1)])
@pytest.mark.story("files-round-trip-exactly")
def test_bounded_read_preserves_universal_newlines(tmp_path, newline, start, stop):
    path = tmp_path / "newlines.txt"
    path.write_bytes(newline.join(["a", "b", "c", ""]).encode())
    result = script_call("READ", "read_file", str(path), start, stop)
    expected = ["1: a", "2: b"] if stop == -1 else ["2: b", "3: c"]
    assert "3 lines total" in result
    assert result.splitlines()[1:] == expected
    assert "\r" not in result


@pytest.mark.story("reads-and-searches-bounded")
def test_read_byte_clipping_labels_requested_not_shown_range(tmp_path):
    path = tmp_path / "numbering.txt"
    path.write_text(("x" * 24 + "\n") * 2000)
    result = script_call("READ", "read_file", str(path), 1, 0)
    assert "requested lines 1-2000 (preview clipped)" in result
    assert "showing lines" not in result
    assert "2000: " not in result


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("failure", ["http", "script", "malformed"])
@pytest.mark.story("failure-never-looks-like-success")
async def test_bash_preview_failure_preserves_lifecycle(
    tools, sandbox, http, monkeypatch, tmp_path, clock, background, failure,
):
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    tools._chat_state["chat"] = {"init": True, "pending": []}
    polls = 0
    previews = 0
    def handler(request):
        nonlocal polls, previews
        if request.method == "POST" and request.url.path == "/sb/files/upload":
            path = Path(request.url.params["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0])
            return httpx.Response(200)
        if launches_bash(request):
            run_launch(request, check=True)
            return httpx.Response(201, json={"id": "p1", "state": "running"})
        if request.method == "GET" and request.url.path == "/sb/processes/p1":
            polls += 1
            done = not background or polls > 1
            return httpx.Response(200, json={"state": "terminal", "exitCode": 0} if done else {"state": "running"})
        if request.method == "POST" and request.url.path == "/sb/processes":
            script = argv_of(request)[2]
            if "f.seek" in script and "lease" not in script:  # preview, not the reaper
                previews += 1
                if previews == 1:
                    if failure == "http": return httpx.Response(503)
                    if failure == "script": return httpx.Response(200, json=process("preview failed", 1))
                    return httpx.Response(200, json=process("not-json"))
            return httpx.Response(200, json=process(run_script(script)))
        pytest.fail(f"unexpected request: {request.method} {request.url.path}")
    http(handler)
    result = await tools.bash("echo lifecycle-output", workdir=str(tmp_path),
        foreground_seconds=0 if background else 30, __user__=USER, __chat_id__="chat")
    assert "Preview unavailable" in result
    if background:
        assert "Backgrounded after" in result
        log = next((tmp_path / "lathe" / "cmd").glob("*/log"))
        async with asyncio.timeout(5):
            while True:
                result = await tools.read(str(log), __user__=USER, __chat_id__="chat")
                if "Background job completed" in result: break
                await asyncio.sleep(0)
        assert "lifecycle-output" in result
    log = next((tmp_path / "lathe" / "cmd").glob("*/log"))
    assert log.read_text() == "lifecycle-output\n"
    assert not (log.parent / "lease").exists(), "lease release must survive a preview failure"


@pytest.mark.story("failure-never-looks-like-success")
async def test_failed_write_does_not_emit_success(tools, sandbox, http, tmp_path):
    tools._chat_state["chat"] = {"init": True, "pending": []}
    parent_file = tmp_path / "not-a-directory"
    parent_file.write_text("occupied")
    emissions = []
    def handler(request):
        assert request.url.path == "/sb/processes"
        script = argv_of(request)[2]
        return httpx.Response(200, json=process(run_script(script)))
    http(handler)
    async def emit(event):
        emissions.append(event)
    result = await tools.write(str(parent_file / "file"), "data", __user__=USER,
                               __chat_id__="chat", __event_emitter__=emit)
    assert result.startswith("Error:")
    assert not any(e["data"]["description"] == "Write complete" for e in emissions)


@pytest.mark.parametrize("text", ["", "short\ntext", "x\n" * 3000, ("é" * 100 + "\n") * 600])
@pytest.mark.story("reads-and-searches-bounded")
def test_output_tail_is_bounded_and_recoverable(text):
    output, truncated, meta = lathe._truncate_tail(text)
    assert len(output.encode()) <= 50 * 1024
    assert len(output.splitlines()) <= 2000
    assert text.endswith(output)
    formatted = lathe._format_bash_result(output, 7, truncated, meta, spill_path="/logs/full")
    assert "Exit code: 7" in formatted
    if truncated:
        assert "/logs/full" in formatted
        assert meta["total_bytes"] == len(text.encode())
    else:
        assert output == text


@pytest.mark.parametrize("build_script", [lathe._build_onboard_script, lathe._build_snapshot_script])
@pytest.mark.story("project-context-on-request")
def test_onboarding_merges_global_and_project_skills(tmp_path, build_script):
    home = tmp_path / "home"
    project = tmp_path / "it's a project"
    for base, instruction, description in [
        (home / ".agents", "global instructions", "global skill"),
        (project, "project instructions", "project skill"),
    ]:
        base.mkdir(parents=True)
        (base / "AGENTS.md").write_text(instruction)
        skill = (base if base == home / ".agents" else base / ".agents") / "skills" / "shared"
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(f"---\nname: shared\ndescription: {description}\n---\nPRIVATE BODY")
    unique = home / ".agents" / "skills" / "global-only"
    unique.mkdir()
    (unique / "SKILL.md").write_text("---\nname: global-only\ndescription: unique global skill\n---\nPRIVATE BODY")
    result = lathe._render_context(run_script(build_script(str(project)), env={**os.environ, "HOME": str(home)}))
    if build_script is lathe._build_onboard_script:
        assert "global instructions" in result and "project instructions" in result
        assert str(project / "AGENTS.md") in result
    else:
        assert "global instructions" not in result and "project instructions" not in result
    assert "- **shared**: project skill" in result
    assert "- **shared**: global skill" not in result
    assert "- **global-only**: unique global skill" in result
    assert f"`{unique / 'SKILL.md'}`" in result
    assert f"`{project / '.agents' / 'skills' / 'shared' / 'SKILL.md'}`" in result
    assert f"`{home / '.agents' / 'skills' / 'shared' / 'SKILL.md'}`" not in result
    assert "PRIVATE BODY" not in result


@pytest.mark.parametrize("existing", [False, True])
@pytest.mark.parametrize("build_script", [lathe._build_onboard_script, lathe._build_snapshot_script])
@pytest.mark.story("project-context-on-request")
def test_onboarding_announces_skill_locations_even_without_skills(tmp_path, existing, build_script):
    home = tmp_path / "home"
    project = tmp_path / "project"
    global_skills = home / ".agents" / "skills"
    project_skills = project / ".agents" / "skills"
    if existing:
        global_skills.mkdir(parents=True)
        project_skills.mkdir(parents=True)
    result = lathe._render_context(run_script(build_script(str(project)), env={**os.environ, "HOME": str(home)}))
    assert f"Scanning global skills via {global_skills}/<skill-name>/SKILL.md" in result
    assert f"Scanning project skills via {project_skills}/<skill-name>/SKILL.md" in result
    assert "<skill-name>/SKILL.md" in result


@pytest.mark.parametrize("build_script", [lathe._build_onboard_script, lathe._build_snapshot_script])
@pytest.mark.parametrize("xdg", [False, True])
@pytest.mark.story("project-context-on-request", "neighbors-share-sandbox")
def test_skill_catalog_scopes_precedence_and_read_only_discovery(tmp_path, build_script, xdg):
    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir()
    (project / "AGENTS.md").write_text("project instructions")
    data = tmp_path / "custom data" if xdg else home / ".local/share"
    environment = {**os.environ, "HOME": str(home)}
    environment.pop("XDG_DATA_HOME", None)
    if xdg:
        environment["XDG_DATA_HOME"] = str(data)
    # Discovery works without a skill store and may neither fetch nor grow one.
    guard = (
        "import socket\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('catalog attempted network access')\n"
        "socket.socket = forbidden\n"
    )
    script = guard + build_script(str(project))
    cold = lathe._render_context(run_script(script, env=environment))
    assert str(project) in cold
    if build_script is lathe._build_onboard_script:
        assert "project instructions" in cold
    assert "No skills found" in cold and "- **" not in cold  # absence stated, nothing listed
    assert not data.exists()

    # Old bundles and other applications' skill stores are not discovery roots.
    for base in (home / ".cache/lathe" / ("a" * 40), data / "other-agent"):
        stale = base / "skills/stale/SKILL.md"
        stale.parent.mkdir(parents=True)
        stale.write_text("---\nname: stale-support\ndescription: ignored\n---\n")
    if xdg:
        ignored = home / ".local/share/lathe/skills/ignored/SKILL.md"
        ignored.parent.mkdir(parents=True)
        ignored.write_text("---\nname: ignored-default-root\n---\n")

    shared = home / ".agents"
    local = data / "lathe"
    project_agents = project / ".agents"
    for base, label in [(shared, "shared"), (local, "Lathe"), (project_agents, "project")]:
        skill = base / "skills" / "my-file-browser" / "SKILL.md"
        skill.parent.mkdir(parents=True)
        skill.write_text(f"---\nname: file-browser\ndescription: {label}\n---\nPRIVATE BODY")
        unique = base / "skills" / "unique" / "SKILL.md"
        unique.parent.mkdir()
        unique.write_text(f"---\nname: {label}-only\ndescription: unique\n---\n")
        result = lathe._render_context(run_script(script, env=environment))
        assert f"- **file-browser**: {label}" in result
        assert f"`{skill}`" in result
        assert result.count("- **file-browser**:") == 1
        assert "PRIVATE BODY" not in result
        assert "stale-support" not in result and "ignored-default-root" not in result
    for base in (shared, local, project_agents):
        assert f"`{base / 'skills/unique/SKILL.md'}`" in result

    # Forgetting is literal: later discovery does not regenerate deleted skills.
    for base, fallback in [(project_agents, "Lathe"), (local, "shared"), (shared, None)]:
        skill = base / "skills/my-file-browser/SKILL.md"
        skill.unlink()
        result = lathe._render_context(run_script(script, env=environment))
        assert not skill.exists()
        if fallback:
            assert f"- **file-browser**: {fallback}" in result
        else:
            assert "- **file-browser**:" not in result


@pytest.mark.story("agent-orients-once")
def test_auto_init_scans_default_workspace_skills(tmp_path):
    home = tmp_path / "home"
    result = lathe._render_context(run_script(lathe._SNAPSHOT_SCRIPT, env={**os.environ, "HOME": str(home)}))
    assert f"Scanning global skills via {home / '.agents' / 'skills'}/<skill-name>/SKILL.md" in result
    assert "Scanning project skills via /home/daytona/workspace/.agents/skills/<skill-name>/SKILL.md" in result


@pytest.mark.parametrize("build_script", [lathe._build_onboard_script, lathe._build_snapshot_script])
@pytest.mark.story("project-context-on-request")
def test_skill_catalog_real_yaml_and_malformed_neighbors(tmp_path, build_script):
    project = tmp_path / "project"
    root = project / ".agents/skills"
    contents = {
        "quoted": 'name: "quoted: skill"\ndescription: "Handles colons: and # hashes"',
        "folded": 'name: folded\ndescription: >-\n  Two lines\n  folded together.',
        "broken": 'name: [unterminated',
        "unsafe": "!!python/object/apply:builtins.dict [[[name, injected]]]",
        "wrong-shape": '[not, a, mapping]',
        "wrong-types": 'name: [not, a, string]\ndescription: 3',
        "bad-timestamp": 'description: 2026-99-99',
        "huge": 'description: ' + 'x' * 17000,
        "deep": 'name: ' + '[' * 1500 + 'x' + ']' * 1500,
    }
    for name, metadata in contents.items():
        path = root / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(f"---\n{metadata}\n---\nPRIVATE BODY")
    # Simulate blank sandbox Python: even an accidental host-library import fails.
    guard = (
        "import builtins, socket\n"
        "original_import = builtins.__import__\n"
        "def limited_import(name, *args, **kwargs):\n"
        "    if name in ('yaml', 'pydantic', 'httpx'):\n"
        "        raise AssertionError('sandbox imported host dependency')\n"
        "    return original_import(name, *args, **kwargs)\n"
        "builtins.__import__ = limited_import\n"
        "def forbidden(*args, **kwargs):\n"
        "    raise AssertionError('sandbox attempted network')\n"
        "socket.socket = forbidden\n"
    )
    raw = run_script(guard + build_script(str(project)),
                     env={**os.environ, "HOME": str(tmp_path / "home")})
    assert "PRIVATE BODY" not in raw
    records = json.loads(raw)["skills"]
    assert all(len(record["metadata"]) <= 16384 for record in records)
    result = lathe._render_context(raw)
    assert "- **quoted: skill**: Handles colons: and # hashes" in result
    assert "- **folded**: Two lines folded together." in result
    for name in ("broken", "unsafe", "wrong-shape", "wrong-types", "bad-timestamp", "huge", "deep"):
        assert f"- **{name}**: Metadata unavailable; read the skill for instructions." in result
        assert f"`{root / name / 'SKILL.md'}`" in result


@pytest.mark.story("agent-orients-once")
async def test_onboard_and_first_snapshot_render_yaml_on_host(tools, sandbox, monkeypatch, http, tmp_path):
    skill = tmp_path / ".agents/skills/example/SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text('---\nname: "host: parsed"\ndescription: >-\n  folded\n  description\n---\nPRIVATE BODY')
    uploaded = {}
    async def upload(valves, sandbox_id, client, path, content):
        uploaded[path] = content.decode()
    monkeypatch.setattr(lathe, "_upload_file", upload)
    monkeypatch.setattr(lathe, "_SNAPSHOT_SCRIPT", lathe._build_snapshot_script(str(tmp_path)))
    def handler(request):
        if request.url.path == "/sandboxes/sb":
            return httpx.Response(200, json={"cpu": 2})
        assert request.url.path == "/sb/processes"
        command = argv_of(request)
        script = command[2] if command[1] == "-c" else uploaded[command[1]]
        raw = run_script(script, env={**os.environ, "HOME": str(tmp_path / "home")})
        return httpx.Response(200, json=process(raw))
    http(handler)
    onboard = await tools.onboard(str(tmp_path), __user__=USER)
    tools._chat_state["yaml"] = {"init": True, "pending": []}
    async with lathe.httpx.AsyncClient() as client:
        await lathe._chat_auto_init(tools.valves, "sb", client, tools._chat_state, "yaml", USER)
    snapshot = "\n".join(lathe._drain_harness_messages(tools._chat_state, "yaml", None))
    for result in (onboard, snapshot):
        assert "- **host: parsed**: folded description" in result
        assert f"`{skill}`" in result
        assert "PRIVATE BODY" not in result


@pytest.mark.parametrize("wrapped", [False, True])
@pytest.mark.story("manual-on-demand")
async def test_rendered_manual(tools, wrapped):
    tools.valves.preview_wrapper_url = "https://wrapper.test" if wrapped else ""
    for page in tools._MANPAGES:
        result = await tools.lathe(page)
        assert len(result) > 500 and not result.startswith("Error:")
        assert not re.search(r"\{(?:tool_catalog|volume_note|destroy_volume_note|preview_access_note)\}", result)
    overview = await tools.lathe()
    assert "bash(" in overview
    assert ("try the wrapper" in overview) == wrapped
    assert "overview" in await tools.lathe("nonexistent")


@pytest.mark.parametrize("computer", [True, False])
@pytest.mark.story("manual-on-demand", "small-agent-copes")
async def test_every_manual_page_is_discoverable(tools, computer):
    # Splitting a manual (#133) only helps if the agent can find the pieces:
    # the overview's page list, the unknown-page index, and the tool schema.
    tools.valves.allow_computer_use = computer
    overview, index = await tools.lathe(), await tools.lathe("nonexistent")
    schema = re.search(r":param manpage: (.*)", type(tools).lathe.__doc__).group(1)
    pages = [page for page in tools._MANPAGES if page != "overview" and (computer or page != "computer")]
    for page in pages:
        assert f'- "{page}":' in overview, page
        assert f"  {page}:" in index, page
        assert f'"{page}"' in schema, page
        assert not (await tools.lathe(page)).startswith(("Error:", "Unknown manpage"))


@pytest.mark.story("decision-time-schema-sufficient", "manual-on-demand")
async def test_manuals_named_in_tool_descriptions_exist(tools):
    # Rare details (expose's upstream_headers) live in a manual the schema
    # names; a renamed or missing page would strand the agent at decision time.
    named = set()
    for name, method in inspect.getmembers(type(tools), inspect.isfunction):
        if not name.startswith("_") and method.__doc__:
            named.update(re.findall(r'lathe\(manpage="([^"]+)"\)', method.__doc__))
    assert {"services", "headers"} <= named
    for page in named:
        assert not (await tools.lathe(page)).startswith(("Error:", "Unknown manpage")), page


@pytest.mark.parametrize("configured", [False, True])
@pytest.mark.story("agent-orients-once")
async def test_chat_init_and_notice_delivery(tools, transport, configured):
    if configured:
        tools.valves.onboarding_instructions = "Use /opt/intranet packages. Keep ${HOME} literal."
        tools.valves.handbook_url = "https://handbook.test/draft.md"
    calls = []
    def handler(request):
        calls.append(request)
        if (request.method, request.url.path) == ("POST", "/sb/processes"):
            return httpx.Response(200, json=process(json.dumps({"sections": ["workspace snapshot"], "skills": []})))
        assert (request.method, request.url.path) == ("GET", "/sandboxes/sb")
        return httpx.Response(200, json={"cpu": 2})
    user = {**USER, "valves": tools.UserValves(env_vars='{"TOKEN":"hidden-value"}')}
    async with httpx.AsyncClient(transport=transport(handler)) as client:
        for _ in range(2):
            await lathe._ensure_chat_init(tools.valves, "sb", client, tools._chat_state, "a", user)
    assert len(calls) == 2
    tools._chat_state["b"] = {"init": True, "pending": []}
    lathe._push_bg_notice(tools._chat_state, "a", "job complete")
    assert lathe._drain_harness_messages(tools._chat_state, "b", None) == []
    delivered = "\n".join(lathe._drain_harness_messages(tools._chat_state, "a", "restarted"))
    assert all(value in delivered for value in ["workspace snapshot", "TOKEN", "job complete", "restarted"])
    assert "hidden-value" not in delivered
    if configured:
        assert tools.valves.onboarding_instructions in delivered
        assert tools.valves.handbook_url in delivered
    assert lathe._drain_harness_messages(tools._chat_state, "a", None) == []


@pytest.mark.parametrize("field", ["onboarding_instructions", "handbook_url"])
@pytest.mark.story("guidance-reaches-agent-literally")
async def test_installation_manual_guidance_is_literal_and_optional(tools, field):
    assert getattr(tools.valves, field) == ""
    assert lathe._installation_guidance(tools.valves) == ""
    before = {page: await tools.lathe(page) for page in ("overview", "services")}
    value = "https://handbook.test/draft.md?x={preview_access_note}&y=${HOME}"
    setattr(tools.valves, field, value)
    for page in before:
        result = await tools.lathe(page)
        assert result.startswith(before[page])
        assert value in result
    setattr(tools.valves, field, " \n ")
    for page in before:
        assert await tools.lathe(page) == before[page]


@pytest.mark.story("guidance-reaches-agent-literally", "agent-orients-once")
async def test_first_image_queues_admin_guidance(tools, monkeypatch, http):
    monkeypatch.setattr(lathe, "_ensure_sandbox", AsyncMock(return_value=("sb", None)))
    tools.valves.onboarding_instructions = "Use the local package mirror."
    tools.valves.handbook_url = "https://handbook.test/current.md"

    def handler(request):
        if request.url.path == "/sandboxes/sb":
            return httpx.Response(503)
        if request.url.path == "/sb/files/download":
            return httpx.Response(200, content=PNG)
        assert (request.method, request.url.path) == ("POST", "/sb/processes")
        return httpx.Response(200, json=process("sandbox text"))

    http(handler)
    image = await tools.view("/image", __user__=USER, __chat_id__="admin-guidance")
    assert image == "data:image/png;base64," + base64.b64encode(PNG).decode()
    result = await tools.read("/text", __user__=USER, __chat_id__="admin-guidance")
    assert tools.valves.onboarding_instructions in result
    assert tools.valves.handbook_url in result
    result = await tools.read("/text", __user__=USER, __chat_id__="admin-guidance")
    assert tools.valves.onboarding_instructions not in result
    assert tools.valves.handbook_url not in result


@pytest.mark.parametrize("tool", ["read", "view"])
@pytest.mark.parametrize("failure", ["http", "missing"])
@pytest.mark.story("agent-orients-once")
async def test_first_failure_delivers_context_once(tools, monkeypatch, http, tmp_path, tool, failure):
    monkeypatch.setattr(lathe, "_ensure_sandbox", AsyncMock(
        side_effect=[("sb", "sandbox recreated"), ("sb", None)]))
    snapshot_done = False
    failing = True

    def handler(request):
        nonlocal snapshot_done
        if request.url.path == "/sandboxes/sb":
            return httpx.Response(200, json={"cpu": 2})
        if request.url.path == "/sb/processes":
            script = argv_of(request)[2]
            if not snapshot_done:
                snapshot_done = True
                return httpx.Response(200, json=process(json.dumps({"sections": ["workspace snapshot"], "skills": []})))
            if failing and failure == "http":
                return httpx.Response(503, text="temporarily unavailable")
            return httpx.Response(200, json=process(run_script(script)))
        assert request.url.path == "/sb/files/download"
        assert tool == "view" and failing
        return httpx.Response(503 if failure == "http" else 404)

    http(handler)
    user = {**USER, "valves": tools.UserValves(env_vars='{"GITHUB_TOKEN":"hidden-value"}')}
    result = await getattr(tools, tool)(str(tmp_path / "missing"), __user__=user, __chat_id__="a")
    assert all(s in result for s in ["sandbox recreated", "workspace snapshot", "GITHUB_TOKEN"])
    assert "hidden-value" not in result
    assert "error:" in result.lower()
    failing = False
    path = tmp_path / "next.txt"
    path.write_text("next result")
    subsequent = await tools.read(str(path), __user__=user, __chat_id__="a")
    assert "next result" in subsequent
    assert not any(s in subsequent for s in ["sandbox recreated", "workspace snapshot", "GITHUB_TOKEN"])


@pytest.mark.parametrize("prefix", ["", "earlier output\n" * 10000], ids=["short", "large"])
@pytest.mark.story("long-work-backgrounds")
async def test_background_bash_poll_delivers_once(tools, sandbox, http, clock, tmp_path, monkeypatch, prefix):
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path))
    log = tmp_path / "cmd" / "job" / "log"
    log.parent.mkdir(parents=True)
    ending = "\n".join(f"final output {n}" for n in range(5))
    log.write_text(prefix + ending + "\n")
    (log.parent / "exit").write_text("7\n")
    (log.parent / "notify").write_text(json.dumps({"chat": "chat"}))
    tools._chat_state["chat"] = {"init": True, "pending": []}
    statuses = iter([httpx.Response(503), httpx.Response(200, json={"state": "running"}),
                     httpx.Response(200, json={"state": "terminal", "exitCode": 7})])
    def handler(request):
        if (request.method, request.url.path) == ("POST", "/sb/processes"):
            script = argv_of(request)[2]
            if "lease" in script:  # the reaper, which claims the notice
                return httpx.Response(200, json=process(run_script(script)))
            return httpx.Response(200, json=process("caller output"))
        if request.method == "DELETE":
            return httpx.Response(204)
        assert (request.method, request.url.path) == ("GET", "/sb/processes/p1")
        return next(statuses)
    http(handler)
    await lathe._poll_bg_bash(tools.valves, "sb", "p1", "job", tools._chat_state, "chat")
    # Observe delivery through an ordinary wrapper, not by draining its queue.
    assert await tools.read("/file", __user__=USER, __chat_id__="other") == "caller output"
    result = await tools.read("/file", __user__=USER, __chat_id__="chat")
    assert result.count("Background job completed") == 1
    assert all(s in result for s in ["job", "Exit code: 7", "final output", "caller output"])
    displayed_tail = result.split("Last lines of output:\n", 1)[1].split("\nFull output:", 1)[0]
    assert displayed_tail == "\n".join(f"  {line}" for line in ending.splitlines())
    assert await tools.read("/file", __user__=USER, __chat_id__="chat") == "caller output"


def shared_sandbox(*, lose_first_poller=False, die_watching=False):
    """One real local "sandbox" (temp files, real scripts) shared by workers.

    die_watching: the first status read fails, as if the worker watching a
    foreground command died; the command itself has already run.
    """
    sessions = {}
    def handler(request):
        if request.method == "POST" and request.url.path == "/sb/files/upload":
            path = Path(request.url.params["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0])
            return httpx.Response(200)
        if (request.method, request.url.path) == ("POST", "/sb/files/folder"):
            return httpx.Response(201)
        if launches_bash(request):
            # The job finishes before the launching worker registers its notice.
            run_launch(request, check=True)
            sessions["count"] = sessions.get("count", 0) + 1
            return httpx.Response(201, json={"id": f"p{sessions['count']}", "state": "running"})
        if request.method == "GET" and request.url.path.startswith("/sb/processes/"):
            # Running at the foreground check, finished for the poller after;
            # with lose_first_poller, the first job's poller never sees it end.
            sessions.setdefault("first", request.url.path)
            if die_watching and not sessions.get("died"):
                sessions["died"] = True
                raise httpx.ConnectError("worker died mid-command")
            reads = sessions[request.url.path] = sessions.get(request.url.path, 0) + 1
            done = reads > 1 and not (lose_first_poller and request.url.path == sessions["first"])
            return httpx.Response(200, json={"state": "terminal", "exitCode": 0} if done else {"state": "running"})
        if request.method == "POST" and request.url.path == "/sb/processes":
            script = argv_of(request)[2]
            return httpx.Response(200, json=process(run_script(script)))
        assert request.method == "DELETE"
        return httpx.Response(204)
    return handler


def two_workers(tools):
    other_worker = lathe.Tools()
    other_worker.valves = tools.valves
    for worker in (tools, other_worker):
        for chat in ("chat", "other"):
            worker._chat_state[chat] = {"init": True, "pending": []}
    return other_worker


async def let_pollers_finish():
    for _ in range(50):
        await asyncio.sleep(0)


@pytest.mark.story("long-work-backgrounds", "many-workers-one-truth")
async def test_poller_does_not_strand_notice_on_its_worker(tools, sandbox, http, clock, tmp_path, monkeypatch):
    # Worker A's poller sees the job finish while the chat is idle; the next
    # call lands on worker B. B must report it, and A must not report it again.
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    other_worker = two_workers(tools)
    http(shared_sandbox())
    started = await tools.bash("echo idle-finish", workdir=str(tmp_path),
                               foreground_seconds=0, __user__=USER, __chat_id__="chat")
    assert "Backgrounded after" in started
    await let_pollers_finish()
    on_b = await other_worker.bash("true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")
    assert on_b.count("Background job completed") == 1 and "idle-finish" in on_b
    on_a = await tools.bash("true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")
    assert "Background job completed" not in on_a


@pytest.mark.story("long-work-backgrounds")
async def test_poller_fast_path_reports_on_any_tool_of_its_worker(tools, sandbox, http, clock, tmp_path, monkeypatch):
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    two_workers(tools)
    http(shared_sandbox())
    await tools.bash("echo fast-path", workdir=str(tmp_path),
                     foreground_seconds=0, __user__=USER, __chat_id__="chat")
    await let_pollers_finish()
    target = tmp_path / "plain.txt"
    target.write_text("plain\n")
    first = await tools.read(str(target), __user__=USER, __chat_id__="chat")
    assert first.count("Background job completed") == 1 and "fast-path" in first
    assert "Background job completed" not in await tools.read(str(target), __user__=USER, __chat_id__="chat")


@pytest.mark.story("long-work-backgrounds")
async def test_command_whose_watcher_died_still_reports_once(tools, sandbox, http, clock, tmp_path, monkeypatch):
    # Intent before effect: the launch script registered the notice, so a
    # foreground call that dies midway cannot lose the command's outcome.
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    other_worker = two_workers(tools)
    http(shared_sandbox(die_watching=True))
    died = await tools.bash("echo survived-restart", workdir=str(tmp_path),
                            __user__=USER, __chat_id__="chat")
    assert died.startswith("Error:") and "survived-restart" not in died
    later = await other_worker.bash("true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")
    assert later.count("Background job completed") == 1 and "survived-restart" in later
    for worker in (tools, other_worker):
        assert "Background job completed" not in await worker.bash(
            "true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")


@pytest.mark.story("long-work-backgrounds")
async def test_foreground_result_is_never_reported_again(tools, sandbox, http, clock, tmp_path, monkeypatch):
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    other_worker = two_workers(tools)
    http(shared_sandbox())
    shown = await tools.bash("echo seen-once", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")
    assert "seen-once" in shown and "Backgrounded" not in shown
    for worker in (other_worker, tools):
        assert "Background job completed" not in await worker.bash(
            "true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")


@pytest.mark.story("long-work-backgrounds")
async def test_released_background_job_reports_its_real_duration(tools, sandbox, http, clock, tmp_path, monkeypatch):
    # The poller's release deletes CMD/pid before any tool call claims the
    # notice (production chat af745571 reported "took 0s" for a 40 s job).
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    two_workers(tools)
    http(shared_sandbox())
    await tools.bash("sleep 2; echo timed", workdir=str(tmp_path),
                     foreground_seconds=0, __user__=USER, __chat_id__="chat")
    await let_pollers_finish()
    assert not list((tmp_path / "lathe" / "cmd").glob("*/pid"))  # released before the claim
    later = await tools.bash("true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")
    assert later.count("Background job completed") == 1
    assert int(re.search(r"\(took (\d+)s\)", later).group(1)) >= 2  # exact values: fixed-mtime test


@pytest.mark.story("long-work-backgrounds")
async def test_notice_duration_uses_sandbox_start_and_end(tools, sandbox, http, tmp_path, monkeypatch):
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path))
    job = tmp_path / "cmd" / "job"
    job.mkdir(parents=True)
    # As after release: the reaper has deleted pid; notify, written at launch, remains.
    for name, content, mtime in (("notify", json.dumps({"chat": "chat"}), 1000),
                                 ("log", "out\n", 1042), ("exit", "0\n", 1042)):
        (job / name).write_text(content)
        os.utime(job / name, (mtime, mtime))
    tools._chat_state["chat"] = {"init": True, "pending": []}
    def handler(request):
        if request.method == "DELETE":
            return httpx.Response(204)
        script = argv_of(request)[2]
        return httpx.Response(200, json=process(run_script(script)))
    http(handler)
    async with lathe.httpx.AsyncClient() as client:
        notices = await lathe._reap_bash_commands(tools.valves, "sb", client, claim_chat="chat")
    assert len(notices) == 1 and "took 42s" in notices[0]


@pytest.mark.story("long-work-backgrounds", "many-workers-one-truth")
async def test_background_notice_survives_lost_poller_on_another_worker(
    tools, sandbox, http, clock, tmp_path, monkeypatch,
):
    # Two Tools instances stand in for two OWUI workers sharing one sandbox.
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    other_worker = lathe.Tools()
    other_worker.valves = tools.valves
    for worker in (tools, other_worker):
        for chat in ("chat", "other"):
            worker._chat_state[chat] = {"init": True, "pending": []}
    http(shared_sandbox(lose_first_poller=True))
    started = await tools.bash("echo cross-worker-output", workdir=str(tmp_path),
                               foreground_seconds=0, __user__=USER, __chat_id__="chat")
    assert "Backgrounded after" in started
    async with asyncio.timeout(5):  # the launching worker's poller gives up
        while clock() < lathe._BG_BASH_POLL_MAX_SECONDS:
            await asyncio.sleep(0)
    for _ in range(50):
        await asyncio.sleep(0)
    assert "Background job completed" not in await tools.bash(
        "true", workdir=str(tmp_path), __user__=USER, __chat_id__="other")
    claimed = await other_worker.bash("true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")
    assert claimed.count("Background job completed") == 1
    assert "cross-worker-output" in claimed and "Exit code: 0" in claimed
    for worker in (tools, other_worker):
        assert "Background job completed" not in await worker.bash(
            "true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")


@pytest.mark.story("long-work-backgrounds", "many-workers-one-truth")
async def test_wait_that_sees_a_job_finish_returns_its_notice(tools, sandbox, http, clock, tmp_path, monkeypatch):
    # The AX playtest (#133): the agent's own bounded wait saw CMD/exit, but the
    # notice came one call later. The job ends during the waiting call, after
    # its start-of-call claim, and its poller (on another worker) never sees it.
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path / "lathe"))
    other_worker = two_workers(tools)
    deferred = []
    def handler(request):
        if request.method == "POST" and request.url.path == "/sb/files/upload":
            path = Path(request.url.params["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0])
            return httpx.Response(200)
        if launches_bash(request):
            if not deferred:  # the background job runs only once the wait has launched
                deferred.append(request)
                return httpx.Response(201, json={"id": "job", "state": "running"})
            if deferred[-1] is not None:
                run_launch(deferred[-1], check=True)
                deferred.append(None)
            run_launch(request, check=True)
            return httpx.Response(201, json={"id": "wait", "state": "running"})
        if request.method == "GET" and request.url.path.startswith("/sb/processes/"):
            done = request.url.path.endswith("/wait")
            return httpx.Response(200, json={"state": "terminal", "exitCode": 0} if done else {"state": "running"})
        if (request.method, request.url.path) == ("POST", "/sb/processes"):
            return httpx.Response(200, json=process(run_script(argv_of(request)[2])))
        assert request.method == "DELETE"
        return httpx.Response(204)
    http(handler)
    started = await tools.bash("echo long-job-output", workdir=str(tmp_path),
                               foreground_seconds=0, __user__=USER, __chat_id__="chat")
    cmd = re.search(r"CMD=(\S+)", started).group(1)
    waited = await other_worker.bash(f"cat {tmp_path}/lathe/cmd/{cmd}/exit && echo waited-ok",
                                     workdir=str(tmp_path), __user__=USER, __chat_id__="chat")
    assert "waited-ok" in waited
    assert waited.count("Background job completed") == 1 and "long-job-output" in waited
    async with asyncio.timeout(5):  # the launching worker's poller gives up
        while clock() < lathe._BG_BASH_POLL_MAX_SECONDS:
            await asyncio.sleep(0)
    for worker in (tools, other_worker):
        assert "Background job completed" not in await worker.bash(
            "true", workdir=str(tmp_path), __user__=USER, __chat_id__="chat")


@pytest.mark.story("long-work-backgrounds")
async def test_poller_treats_expired_process_record_as_finished(tools, http, clock, tmp_path, monkeypatch):
    # Daytona drops finished process records on its own schedule.
    monkeypatch.setattr(lathe, "_EPHEMERAL_ROOT", str(tmp_path))
    job = tmp_path / "cmd" / "job"
    job.mkdir(parents=True)
    for name, content in (("log", "late output\n"), ("exit", "0\n"), ("notify", json.dumps({"chat": "chat"}))):
        (job / name).write_text(content)
    tools._chat_state["chat"] = {"init": True, "pending": []}

    def handler(request):
        if request.method == "GET":
            return httpx.Response(404, json={"code": "PROCESS_NOT_FOUND"})
        return httpx.Response(201, json=process(run_script(argv_of(request)[2])))

    http(handler)
    await lathe._poll_bg_bash(tools.valves, "sb", "p1", "job", tools._chat_state, "chat")
    assert clock() < 5 and not (job / "lease").exists()
    assert (job / "reap").exists(), "the finished job was not released"


@pytest.mark.story("long-work-backgrounds")
async def test_background_bash_poll_deadline(tools, http, clock, monkeypatch):
    tools._chat_state["chat"] = {"init": True, "pending": []}
    requests = []
    def handler(request):
        requests.append(request)
        assert (request.method, request.url.path) == ("GET", "/sb/processes/p1")
        return httpx.Response(200, json={"state": "running"})
    http(handler)
    monkeypatch.setattr(lathe, "_BG_BASH_POLL_MAX_SECONDS", 5)
    await asyncio.wait_for(lathe._poll_bg_bash(
        tools.valves, "sb", "p1", "job", tools._chat_state, "chat"), 1)
    assert clock() >= 5
    assert requests and len(requests) < 10
    assert tools._chat_state["chat"]["pending"] == []


def record(status="running", sandbox_id="sb", **details):
    return {"id": sandbox_id, "status": status, "labels": {"test": USER["email"]}, **details}


def listing(*records):
    return httpx.Response(200, json={"sandboxes": list(records), "next_cursor": None})


SEARCH, GET = ("GET", "/sandboxes/search"), ("GET", "/sandboxes/sb")
RESUME, START = ("POST", "/sandboxes/sb/resume"), ("POST", "/sandboxes/sb/start")
EXECUTE = ("POST", "/sb/processes")


@pytest.fixture
def lifecycle(tools, transport):
    """Drive _ensure_sandbox through authoritative records; returns (call log, invoke)."""
    calls = []

    async def ensure(*records, action=202):
        observations = iter(records)

        def handler(request):
            call = (request.method, request.url.path)
            calls.append(call)
            if call == SEARCH:
                return listing(record("stale-index-status"))
            if call == GET:
                return httpx.Response(200, json=next(observations))
            if call in (RESUME, START):
                return httpx.Response(action, json={"id": "sb", "status": "assigned"})
            assert call == EXECUTE
            return httpx.Response(201, json=process("ready"))

        async with httpx.AsyncClient(transport=transport(handler)) as client:
            return await lathe._ensure_sandbox(tools.valves, USER["email"], client)

    return calls, ensure


@pytest.mark.story("first-call-just-works")
async def test_started_tool_request_budget(tools, http):
    tools._chat_state["chat"] = {"init": True, "pending": []}
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if calls[-1] == SEARCH:
            assert json.loads(request.url.params["labels"]) == {"test": USER["email"]}
            return listing(record())
        if calls[-1] == GET:
            return httpx.Response(200, json=record())
        assert calls[-1] == EXECUTE
        return httpx.Response(201, json=process("" if argv_of(request)[0] == "mkdir" else "file contents"))

    http(handler)
    for _ in range(2):
        before = len(calls)
        assert await tools.read("/file", __user__=USER, __chat_id__="chat") == "file contents"
        assert calls[before:] == [SEARCH, GET, EXECUTE, EXECUTE]


@pytest.mark.story("first-call-just-works")
async def test_toolbox_url_comes_from_the_sandbox_region(tools, http):
    tools.valves.daytona_proxy_url = ""
    tools._chat_state["chat"] = {"init": True, "pending": []}
    hosts = []

    def handler(request):
        if request.url.path == "/sandboxes/search":
            return listing(record(sandbox_id="regional"))
        if request.url.host == "api.test":
            return httpx.Response(200, json=record(sandbox_id="regional",
                                                   toolbox_proxy_url="https://region.test/toolbox"))
        hosts.append(str(request.url.copy_with(query=None)))
        return httpx.Response(201, json=process("contents"))

    http(handler)
    assert await tools.read("/file", __user__=USER, __chat_id__="chat") == "contents"
    assert set(hosts) == {"https://region.test/toolbox/regional/processes"}


@pytest.mark.parametrize("initial", ["created", "stopped", "paused", "booting"])
@pytest.mark.parametrize("failure", ["http", "timeout", "mkdir"])
@pytest.mark.story("first-call-just-works")
async def test_startup_readiness_retries_and_creates_workspace(
    tools, transport, clock, tmp_path, initial, failure,
):
    observations = iter(["running"] if initial == "created" else [initial, "running"])
    workspace = tmp_path / "workspace with spaces"
    attempts = []

    def handler(request):
        call = (request.method, request.url.path)
        if call == SEARCH:
            return listing() if initial == "created" else listing(record())
        if call == ("POST", "/sandboxes"):
            return httpx.Response(202, json={"id": "sb", "status": "pending"})
        if call == GET:
            return httpx.Response(200, json=record(next(observations)))
        if call in (START, RESUME):
            return httpx.Response(202, json={})
        assert call == EXECUTE
        attempts.append(argv_of(request))
        if len(attempts) == 1:
            if failure == "timeout":
                raise httpx.ReadTimeout("toolbox starting", request=request)
            if failure == "http":
                return httpx.Response(503)
            return httpx.Response(201, json=process("mkdir failed", 1))
        # Execute the shipped readiness command, with only its absolute root
        # redirected to a real temporary directory.
        argv = [arg.replace("/home/daytona/workspace", str(workspace)) for arg in attempts[-1]]
        result = subprocess.run(argv, capture_output=True, text=True)
        return httpx.Response(201, json=process(result.stdout, result.returncode))

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        sandbox_id, _ = await lathe._ensure_sandbox(tools.valves, USER["email"], client)
    assert sandbox_id == "sb" and workspace.is_dir()
    assert len(attempts) == 1 + lathe._TOOLBOX_STABLE_PROBES and clock() >= 1


PROXY_401 = httpx.Response(401, json={"code": "UNAUTHORIZED", "message": "unauthorized", "source": "DAYTONA_PROXY"})


@pytest.mark.story("return-after-absence", "upstream-failure-legible")
async def test_wake_waits_out_proxy_auth_flapping(transport, clock):
    # Observed live (#134): after a wake the proxy accepts one request, then
    # refuses the next. Readiness resets on any refusal and waits for a run.
    script = iter([process(), PROXY_401, process(), process(), process()])
    seen = []
    def handler(request):
        call = (request.method, request.url.path)
        seen.append(call)
        if call == SEARCH:
            return listing(record("stopped"))
        if call == GET:
            return httpx.Response(200, json=record("running" if START in seen else "stopped"))
        if call == START:
            return httpx.Response(202, json={})
        assert call == EXECUTE
        response = next(script)
        return response if isinstance(response, httpx.Response) else httpx.Response(201, json=response)
    async with httpx.AsyncClient(transport=transport(handler)) as client:
        sandbox_id, _ = await lathe._ensure_sandbox(lathe.Tools().valves.model_copy(update={
            "daytona_api_key": "k", "deployment_label": "test", "daytona_api_url": "https://api.test",
            "daytona_proxy_url": "https://proxy.test"}), USER["email"], client)
    assert sandbox_id == "sb" and seen.count(EXECUTE) == 5  # success, refusal, then three in a row


@pytest.mark.story("upstream-failure-legible", "small-agent-copes")
async def test_proxy_refusal_says_nothing_ran_and_retry_is_safe(tools, sandbox, http):
    http(lambda request: PROXY_401)
    result = await tools.read("/home/daytona/workspace/x", __user__=USER, __chat_id__="c")
    assert result.startswith("Error:") and "nothing ran" in result and "retry" in result
    # Other 401s are not explained away as wake flapping.
    http(lambda request: httpx.Response(401, json={"code": "UNAUTHORIZED", "source": "DAYTONA_API"}))
    result = await tools.read("/home/daytona/workspace/x", __user__=USER, __chat_id__="c")
    assert "nothing ran" not in result and "401" in result


@pytest.mark.parametrize("failure", ["http", "timeout", "mkdir"])
@pytest.mark.story("upstream-failure-legible")
async def test_started_workspace_failure_never_runs_tool(tools, http, clock, failure):
    tools._chat_state["chat"] = {"init": True, "pending": []}
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if calls[-1] == SEARCH:
            return listing(record())
        if calls[-1] == GET:
            return httpx.Response(200, json=record())
        assert calls[-1] == EXECUTE
        assert argv_of(request) == ["mkdir", "-p", "/home/daytona/workspace"]
        if failure == "timeout":
            raise httpx.ReadTimeout("sandbox paused after lookup", request=request)
        if failure == "http":
            return httpx.Response(503)
        return httpx.Response(201, json=process("workspace path is a file", 1))

    http(handler)
    result = await tools.read("/file", __user__=USER, __chat_id__="chat")
    assert "workspace could not be prepared" in result and "Retry this tool call" in result
    assert len(calls) == 3 and clock() == 0


@pytest.mark.story("upstream-failure-legible")
async def test_startup_workspace_failure_is_bounded(tools, transport, clock):
    attempts = []

    def handler(request):
        call = (request.method, request.url.path)
        if call == SEARCH:
            return listing()
        if call == ("POST", "/sandboxes"):
            return httpx.Response(202, json={"id": "sb"})
        if call == GET:
            return httpx.Response(200, json=record())
        assert call == EXECUTE
        attempts.append(request)
        return httpx.Response(201, json=process("mkdir failed", 1))

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        with pytest.raises(RuntimeError, match="could not prepare the workspace"):
            await lathe._ensure_sandbox(tools.valves, USER["email"], client)
    assert len(attempts) == 30 and clock() == 30


@pytest.mark.parametrize("status,code,labels", [
    ("deleted", 200, {"test": USER["email"]}), ("running", 404, {}),
    ("running", 200, {"test": "someone-else@example.test"}), ("running", 200, {}),
])
@pytest.mark.story("never-touch-what-it-does-not-own", "provisioning-elsewhere")
async def test_stale_discovery_never_selects_sandbox(tools, transport, status, code, labels):
    tools.valves.auto_create_sandbox = False
    tools.valves.sandbox_missing_message = "provision externally"
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if calls[-1] == SEARCH:
            return listing(record())
        assert calls[-1] == GET
        return httpx.Response(code, json={**record(status), "labels": labels})

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        with pytest.raises(RuntimeError, match="provision externally"):
            await lathe._ensure_sandbox(tools.valves, USER["email"], client)
    assert calls == [SEARCH, GET]


@pytest.mark.parametrize("deployment,email,expected", [
    ("chat.a.test", "alice@example.test", "a-alice"),
    ("chat.a.test", "bob@example.test", "a-bob"),
    ("chat.b.test", "alice@example.test", "b-alice"),
    ("chat.b.test", "carol@example.test", None),
])
@pytest.mark.story("users-cannot-reach-each-other", "deployments-share-account")
async def test_shared_account_lookup_selects_only_this_owner_in_this_deployment(tools, transport, deployment, email, expected):
    # One Daytona account, two deployments, several owners. The index is lax
    # (returns every sandbox whatever the filter), so only Lathe's own checks
    # of the authoritative per-ID record keep owners and deployments apart.
    fleet = {
        "a-alice": {"chat.a.test": "alice@example.test"},
        "a-bob": {"chat.a.test": "bob@example.test"},
        "b-alice": {"chat.b.test": "alice@example.test"},
        "a-carol-search-only": {"chat.a.test": "carol@example.test"},
    }
    # The index claims carol owns a sandbox in deployment b; its record disagrees.
    index = {**fleet, "a-carol-search-only": {"chat.b.test": "carol@example.test"}}
    tools.valves.deployment_label = deployment
    fetched = []

    def handler(request):
        if request.url.path == "/sandboxes/search":
            assert json.loads(request.url.params["labels"]) == {deployment: email}
            return listing(*({"id": sid, "status": "running", "labels": labels} for sid, labels in index.items()))
        sid = request.url.path.rsplit("/", 1)[1]
        fetched.append(sid)
        return httpx.Response(200, json={"id": sid, "status": "running", "labels": fleet[sid]})

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        found = await lathe._find_sandbox(tools.valves, email, client)
    assert (found and found["id"]) == expected
    # Records the index already shows as someone else's are never even fetched.
    assert all(index[sid].get(deployment, email) == email for sid in fetched)


@pytest.mark.story("never-touch-what-it-does-not-own")
async def test_deleted_ghosts_in_search_do_not_make_association_ambiguous(tools, transport):
    states = {"ghost": "deleted", "leaving": "deleting", "sb": "running"}

    def handler(request):
        if request.url.path == "/sandboxes/search":
            return listing(*(record(sandbox_id=sid) for sid in states))
        if request.url.path.startswith("/sandboxes/"):
            sid = request.url.path.rsplit("/", 1)[1]
            return httpx.Response(200, json=record(states[sid], sid))
        assert request.url.path == "/sb/processes"
        return httpx.Response(201, json=process())

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        assert await lathe._ensure_sandbox(tools.valves, USER["email"], client) == ("sb", None)


def fake_creation(deleted=()):
    """Daytona create semantics: a key replays its sandbox, even a deleted one."""
    state = SimpleNamespace(by_key={}, bodies=[], deleted=set(deleted))

    def create(request):
        body = json.loads(request.content)
        state.bodies.append(body)
        sid = state.by_key.setdefault(body["idempotency_key"], f"sb{len(state.by_key)}")
        return httpx.Response(202, json={"id": sid, "status": "pending"})

    def get(request):
        sid = request.url.path.rsplit("/", 1)[1]
        return httpx.Response(200, json=record("deleted" if sid in state.deleted else "running", sid))

    state.create, state.get = create, get
    return state


@pytest.mark.story("one-sandbox-per-user", "many-workers-one-truth")
async def test_concurrent_first_calls_converge_by_idempotency_key(tools, transport):
    cloud = fake_creation()
    lookups = 0
    both_looked_up = asyncio.Event()

    async def handler(request):
        nonlocal lookups
        if request.url.path == "/sandboxes/search":
            lookups += 1
            if lookups == 2:
                both_looked_up.set()
            await both_looked_up.wait()
            return listing()
        if (request.method, request.url.path) == ("POST", "/sandboxes"):
            return cloud.create(request)
        if request.url.path.startswith("/sandboxes/"):
            return cloud.get(request)
        assert request.url.path == "/sb0/processes"
        return httpx.Response(201, json=process("ready"))

    async with (
        httpx.AsyncClient(transport=transport(handler)) as first,
        httpx.AsyncClient(transport=transport(handler)) as second,
    ):
        results = await asyncio.gather(
            lathe._ensure_sandbox(tools.valves, USER["email"], first),
            lathe._ensure_sandbox(tools.valves, USER["email"], second),
        )
    assert {sid for sid, _ in results} == {"sb0"}
    assert len(cloud.bodies) == 2 and len(cloud.by_key) == 1


@pytest.mark.story("one-sandbox-per-user")
async def test_creation_walks_past_deleted_replays(tools, transport):
    cloud = fake_creation(deleted={"sb0", "sb1"})

    def handler(request):
        if request.url.path == "/sandboxes/search":
            return listing()
        return cloud.create(request) if request.method == "POST" else cloud.get(request)

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        assert (await lathe._create_sandbox(tools.valves, USER["email"], client))["id"] == "sb2"
        # Another worker walks the same sequence to the same sandbox.
        assert (await lathe._create_sandbox(tools.valves, USER["email"], client))["id"] == "sb2"
    assert len(cloud.by_key) == 3


@pytest.mark.story("one-sandbox-per-user", "fleet-legible")
def test_create_request_uses_readable_display_name_without_changing_owner(tools):
    tools.valves.deployment_label = "chat.adamsmith.as/v2"
    request = lathe._create_request(tools.valves, "ada+lab@example.test")
    assert re.fullmatch(r"lathe-chat-adamsmith-as-v2-ada-lab-[a-f0-9]{8}", request["name"])
    assert request["labels"] == {"chat.adamsmith.as/v2": "ada+lab@example.test"}
    other = lathe._create_request(tools.valves, "ada+lab@other.test")
    assert request["name"] != other["name"]


@pytest.mark.story("creation-cannot-steal-identity")
async def test_create_request_carries_valves_and_protects_identity(tools, transport):
    cloud = fake_creation()
    v = tools.valves
    v.idle_pause_minutes, v.max_run_minutes, v.cpu_cores, v.memory_gib, v.disk_max_gib = 7, 90, 1.5, 3, 40
    v.sandbox_image, v.sandbox_region = "lathe-image", "us-east-ash-1"
    v.sandbox_create_overrides = '{"memory_max_mib": 8192}'
    transport_handler = transport(lambda r: cloud.create(r) if r.method == "POST" else cloud.get(r))
    async with httpx.AsyncClient(transport=transport_handler) as client:
        await lathe._create_sandbox(v, USER["email"], client)
    body = cloud.bodies[0]
    assert body["lifecycle_policy"] == {"idle_expiry_seconds": 420, "on_idle_timeout": "pause",
                                        "timeout_seconds": 5400, "on_timeout": "pause"}
    assert (body["cpu"], body["memory_mib"], body["disk_max_mib"], body["memory_max_mib"]) == (1.5, 3072, 40960, 8192)
    assert (body["image"], body["region_id"], body["persistent"]) == ("lathe-image", "us-east-ash-1", True)
    assert body["labels"] == {"test": USER["email"]}
    assert re.fullmatch(r"[A-Za-z0-9._-]{1,128}", body["name"]) and "volumes" not in body
    assert not {"delete", "stop"} & set(body["lifecycle_policy"].values())
    for key in ("name", "labels", "volumes", "persistent", "idempotency_key"):
        v.sandbox_create_overrides = json.dumps({key: "x"})
        with pytest.raises(ValueError, match=key):
            lathe._create_request(v, USER["email"])


@pytest.mark.story("one-sandbox-per-user")
async def test_creation_rejects_foreign_replay(tools, transport):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(202, json={"id": "sb"})
        return httpx.Response(200, json={**record(), "labels": {"test": "someone-else@example.test"}})

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        with pytest.raises(RuntimeError, match="will not select it"):
            await lathe._create_sandbox(tools.valves, USER["email"], client)


@pytest.mark.story("refused-settings-reach-admin")
async def test_refused_settings_reach_the_administrator(tools, transport):
    handler = transport(lambda r: httpx.Response(400, json={"message": "exceeds the plan maximum"}))
    async with httpx.AsyncClient(transport=handler) as client:
        with pytest.raises(RuntimeError, match="exceeds the plan maximum.*valves"):
            await lathe._create_sandbox(tools.valves, USER["email"], client)


@pytest.mark.story("never-touch-what-it-does-not-own")
async def test_deletion_in_progress_never_creates_replacement(lifecycle, clock):
    calls, ensure = lifecycle
    with pytest.raises(RuntimeError, match="Retry after deletion completes"):
        await ensure(record("deleting"))
    assert calls == [SEARCH, GET] and clock() == 0


@pytest.mark.parametrize("status,warning,action", [
    ("running", None, None),
    ("stopped", "woke from stopped", START),
    ("paused", "processes and interpreter state were kept", RESUME),
])
@pytest.mark.story("return-after-absence")
async def test_lifecycle_ready_and_restartable_states(lifecycle, clock, status, warning, action):
    calls, ensure = lifecycle
    sandbox_id, message = await ensure(record(status), *([record()] if action else []))
    assert sandbox_id == "sb"
    assert (message is None) if warning is None else warning in message
    assert [c for c in calls if c in (START, RESUME)] == ([action] if action else [])
    # A wake waits for consecutive authenticated probes (#134); a running sandbox needs one.
    assert calls.count(EXECUTE) == (lathe._TOOLBOX_STABLE_PROBES if action else 1)
    assert (clock() > 0) == bool(action)


@pytest.mark.parametrize("initial,terminal,action", [
    ("stopping", "stopped", START), ("pausing", "paused", RESUME),
])
@pytest.mark.story("return-after-absence")
async def test_lifecycle_transition_restarts_once_after_terminal_state(lifecycle, clock, initial, terminal, action):
    # Daytona's read model may briefly remain at the terminal state after the
    # request. That must not cause duplicate requests.
    calls, ensure = lifecycle
    await ensure(*(record(s) for s in (initial, terminal, terminal, "assigned", "booting", "running")))
    assert calls[:4] == [SEARCH, GET, GET, action]
    assert sum(c in (START, RESUME) for c in calls) == 1
    assert clock() > 0


@pytest.mark.story("many-workers-one-truth", "return-after-absence")
async def test_lifecycle_resume_lost_to_another_worker_is_not_an_error(lifecycle, clock):
    _, ensure = lifecycle
    assert (await ensure(record("paused"), record("assigned"), record(), action=409))[0] == "sb"


@pytest.mark.parametrize("status", ["queued", "pending", "assigned", "booting"])
@pytest.mark.story("return-after-absence")
async def test_lifecycle_in_flight_states_wait_without_starting(lifecycle, clock, status):
    calls, ensure = lifecycle
    assert await ensure(record(status), record()) == ("sb", None)
    assert not {START, RESUME} & set(calls) and clock() > 0


@pytest.mark.parametrize("status,details,message", [
    ("failed", {"error": "broken host"}, "broken host"),
    ("lost", {}, "Sandbox is lost"),
    ("new_daytona_state", {}, "unsupported Daytona status"),
])
@pytest.mark.story("upstream-failure-legible")
async def test_lifecycle_terminal_failures_are_immediate(lifecycle, clock, status, details, message):
    _, ensure = lifecycle
    with pytest.raises(RuntimeError, match=message):
        await ensure(record(status, **details))
    assert clock() == 0


@pytest.mark.story("upstream-failure-legible")
async def test_stuck_boot_is_bounded_and_reports_daytona_reason(lifecycle, clock):
    _, ensure = lifecycle
    with pytest.raises(RuntimeError, match="Timed out.*booting.*could not start"):
        await ensure(*[record("booting", error="the sandbox could not start")] * 200)
    assert 120 <= clock() < 130


@pytest.mark.parametrize("paginated", [False, True])
@pytest.mark.story("one-sandbox-per-user")
async def test_duplicate_sandbox_association_refuses_use_and_destroy(tools, http, paginated):
    calls = []

    def handler(request):
        calls.append((request.method, request.url.path))
        if calls[-1] == SEARCH:
            if paginated and "cursor" not in request.url.params:
                return httpx.Response(200, json={"sandboxes": [record(sandbox_id="a")], "next_cursor": "second"})
            if paginated:
                assert request.url.params["cursor"] == "second"
                assert json.loads(request.url.params["labels"]) == {"test": USER["email"]}
                return listing(record(sandbox_id="b"))
            return listing(record(sandbox_id="a"), record(sandbox_id="b"))
        assert request.method == "GET"
        return httpx.Response(200, json=record(sandbox_id=request.url.path.rsplit("/", 1)[1]))

    http(handler)
    async with lathe.httpx.AsyncClient() as client:
        with pytest.raises(RuntimeError, match="Multiple sandboxes"):
            await lathe._ensure_sandbox(tools.valves, USER["email"], client)
    assert "Multiple sandboxes" in await tools.destroy(__user__=USER, __event_call__=AsyncMock(return_value=True))
    assert {method for method, _ in calls} == {"GET"}


@pytest.mark.story("upstream-failure-legible")
async def test_resume_that_stops_fails_without_polling_until_timeout(lifecycle, clock):
    _, ensure = lifecycle
    with pytest.raises(RuntimeError, match="Sandbox stopped again after"):
        await ensure(record("paused"), record("assigned"), record("stopped"))
    assert clock() < 10


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.story("failure-never-looks-like-success")
async def test_truncated_tool_output_fails_closed(tools, transport, late):
    def handler(request):
        if request.method == "POST":
            data = process("partial information")
            data["logs"].update(truncatedHead=not late, eof=not late, nextCursor="c1")
            return httpx.Response(201, json=data)
        assert request.url.params["cursor"] == "c1"
        return httpx.Response(200, json={"truncatedHead": True, "eof": True})

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        with pytest.raises(lathe._ToolFailure, match="incomplete tool output"):
            await lathe._run_sandbox_script(tools.valves, "sb", client, "pass", error_prefix="script failed")


@pytest.mark.parametrize("auto_create", [True, False])
@pytest.mark.story("destroy-confirmed-and-complete")
async def test_destroy_requires_consent_and_authoritative_completion(tools, http, clock, auto_create):
    tools.valves.auto_create_sandbox = auto_create
    calls = []
    responses = iter([
        listing(record()), httpx.Response(200, json=record()), httpx.Response(202),
        httpx.Response(200, json=record("deleting")), httpx.Response(200, json=record("deleted")),
    ])

    def handler(request):
        calls.append((request.method, request.url.path))
        return next(responses)

    http(handler)
    assert "cannot confirm" in await tools.destroy(__user__=USER)
    assert "cancelled" in await tools.destroy(__user__=USER, __event_call__=AsyncMock(return_value=False))
    assert calls == []
    result = await tools.destroy(__user__=USER, __event_call__=AsyncMock(return_value=True))
    assert result.startswith("Destroyed 1 sandbox")
    assert ("will be created" in result) == auto_create
    assert calls == [SEARCH, GET, ("DELETE", "/sandboxes/sb"), GET, GET]


@pytest.mark.parametrize("guidance", ["", "Delete it at https://api.bayleaf.dev/dashboard."])
@pytest.mark.story("deletion-elsewhere", "stale-schema-tolerated")
async def test_disabled_destroy_refuses_direct_calls_and_updates_overview(tools, guidance):
    tools.valves.auto_create_sandbox = False
    tools.valves.allow_sandbox_destroy = False
    tools.valves.sandbox_destroy_disabled_message = guidance
    confirm = AsyncMock(return_value=True)

    result = await tools.destroy(__user__=USER, __event_call__=confirm)
    confirm.assert_not_called()
    assert "Sandbox deletion is disabled" in result
    overview = await tools.lathe()
    assert result in overview
    assert "destroy()" not in overview
    assert "provisioning is handled separately" in overview
    if guidance:
        assert guidance in result


@pytest.mark.story("deletion-elsewhere")
async def test_destroy_refuses_when_disabled_during_confirmation(tools):
    async def confirm(_event):
        tools.valves = tools.valves.model_copy(update={"allow_sandbox_destroy": False})
        return True

    result = await tools.destroy(__user__=USER, __event_call__=confirm)
    assert "Sandbox deletion is disabled" in result


@pytest.mark.parametrize("tool,status,steps", [
    ("pause", "running", [("pause", "pausing", "paused")]),
    ("pause", "paused", []),
    ("pause", "stopped", []),
    ("stop", "running", [("stop", "stopping", "stopped")]),
    ("stop", "paused", [("resume", "assigned", "running"), ("stop", "stopping", "stopped")]),
    ("stop", "stopped", []),
])
@pytest.mark.story("pause-and-stop-on-demand")
async def test_sandbox_standby_uses_only_control_plane(tools, http, clock, tool, status, steps):
    tools.valves.auto_create_sandbox = False
    tools.valves.allow_sandbox_destroy = False
    running = {**record(), "persistent": True}
    original = {**running, "status": status}
    confirmation = AsyncMock(return_value=True)
    responses = [
        (*SEARCH, listing(original)),
        (*GET, httpx.Response(200, json=original)),
    ]
    if tool == "stop" and steps:
        responses.append((*GET, httpx.Response(200, json=original)))
    previous = status
    for action, accepted, final in steps:
        responses.extend([
            ("POST", f"/sandboxes/sb/{action}", httpx.Response(202, json={"id": "sb", "status": accepted})),
            (*GET, httpx.Response(200, json={**running, "status": previous})),
            (*GET, httpx.Response(200, json={**running, "status": accepted})),
            (*GET, httpx.Response(200, json={**running, "status": final})),
        ])
        previous = final
    pending = iter(responses)

    def handler(request):
        method, path, response = next(pending)
        assert (request.method, request.url.path) == (method, path)
        if method == "POST" and tool == "stop":
            confirmation.assert_awaited_once()
        return response

    http(handler)
    kwargs = {"__event_call__": confirmation} if tool == "stop" else {}
    result = await getattr(tools, tool)(__user__=USER, **kwargs)
    assert (steps[-1][2] if steps else f"already {status}") in result
    assert next(pending, None) is None


@pytest.mark.story("pause-and-stop-on-demand")
async def test_stop_requires_confirmation_and_keeps_sandbox_when_cancelled(tools, http):
    assert "cannot confirm" in await tools.stop(__user__=USER)

    original = {**record(), "persistent": True}
    def handler(request):
        assert request.method == "GET"
        if request.url.path == SEARCH[1]:
            return listing(original)
        assert request.url.path == GET[1]
        return httpx.Response(200, json=original)

    http(handler)
    confirm = AsyncMock(return_value=False)
    assert "cancelled" in await tools.stop(__user__=USER, __event_call__=confirm)
    confirm.assert_awaited_once()


@pytest.mark.parametrize("tool", ["pause", "stop"])
@pytest.mark.story("provisioning-elsewhere", "pause-and-stop-on-demand")
async def test_standby_does_not_create_missing_sandbox(tools, http, tool):
    def handler(request):
        assert (request.method, request.url.path) == SEARCH
        return listing()

    http(handler)
    confirm = AsyncMock(return_value=True)
    kwargs = {"__event_call__": confirm} if tool == "stop" else {}
    assert "No sandbox found" in await getattr(tools, tool)(__user__=USER, **kwargs)
    confirm.assert_not_called()


@pytest.mark.story("never-touch-what-it-does-not-own")
async def test_stop_does_not_touch_reassociated_sandbox(tools, http):
    original = {**record(), "persistent": True}
    responses = iter([
        listing(original), httpx.Response(200, json=original),
        httpx.Response(200, json={**original, "labels": {"test": "another@example.test"}}),
    ])

    def handler(request):
        assert request.method == "GET"
        return next(responses)

    http(handler)
    result = await tools.stop(__user__=USER, __event_call__=AsyncMock(return_value=True))
    assert "no longer associated" in result


@pytest.mark.story("pause-and-stop-on-demand")
async def test_stop_joins_concurrent_resume(tools, http, clock):
    paused = record("paused", persistent=True)
    responses = iter([
        (*SEARCH, listing(paused)),
        (*GET, httpx.Response(200, json=paused)),
        (*GET, httpx.Response(200, json=paused)),
        (*RESUME, httpx.Response(409)),
        (*GET, httpx.Response(200, json=record("booting", persistent=True))),
        (*GET, httpx.Response(200, json=record(persistent=True))),
        ("POST", "/sandboxes/sb/stop", httpx.Response(202)),
        (*GET, httpx.Response(200, json=record("stopped", persistent=True))),
    ])

    def handler(request):
        method, path, response = next(responses)
        assert (request.method, request.url.path) == (method, path)
        return response

    http(handler)
    result = await tools.stop(__user__=USER, __event_call__=AsyncMock(return_value=True))
    assert result.startswith("Sandbox stopped.")
    assert next(responses, None) is None


@pytest.mark.story("reads-and-searches-bounded")
async def test_execute_follows_log_pages_and_separates_channels(tools, transport):
    def handler(request):
        if request.method == "POST":
            return httpx.Response(201, json={"id": "p1", "state": "terminal", "exitCode": 0, "logs": {
                "frames": [{"channel": "stdout", "data": "one "}, {"channel": "stderr", "data": "warning"}],
                "nextCursor": "c1", "eof": False}})
        assert (request.url.path, request.url.params["cursor"]) == ("/sb/processes/p1/logs", "c1")
        return httpx.Response(200, json={"frames": [{"channel": "stdout", "data": "two"}], "eof": True})

    async with httpx.AsyncClient(transport=transport(handler)) as client:
        assert await lathe._execute(tools.valves, "sb", client, ["true"]) == (0, "one two", "warning")


@pytest.mark.story("failure-never-looks-like-success")
async def test_killed_script_is_a_failure_not_empty_success(tools, transport):
    handler = transport(lambda r: httpx.Response(201, json={
        "id": "p1", "state": "terminal", "signal": "SIGKILL", "reason": "timed_out", "logs": {"frames": [], "eof": True}}))
    async with httpx.AsyncClient(transport=handler) as client:
        with pytest.raises(lathe._ToolFailure, match="timed_out"):
            await lathe._run_sandbox_script(tools.valves, "sb", client, "pass", error_prefix="script failed")


@pytest.mark.parametrize("payload,mime", [
    (PNG, "png"), (b"\xff\xd8\xff\xe0", "jpeg"), (b"GIF89a", "gif"),
    (b"RIFF0000WEBP", "webp"), (b"<svg/>", None), (b"\x89PNG", None),
])
@pytest.mark.story("agent-sees-the-image")
async def test_view_content_detection(tools, transport, payload, mime):
    def handler(request):
        assert (request.method, request.url.path) == ("GET", "/sb/files/download")
        assert request.url.params["path"] == "/misleading.txt"
        return httpx.Response(200, content=payload)
    async with httpx.AsyncClient(transport=transport(handler)) as client:
        result = await lathe._core_view(tools.valves, "sb", client, path="/misleading.txt")
    if mime:
        assert result == f"data:image/{mime};base64,{base64.b64encode(payload).decode()}"
    else:
        assert result.startswith("Error:")


@pytest.mark.story("person-sees-without-agent")
async def test_show_delivers_only_to_ui(tools, sandbox, http):
    payloads = {"/chart.png": PNG, "/photo.webp": b"RIFF0000WEBP"}
    def handler(request):
        assert (request.method, request.url.path) == ("GET", "/sb/files/download")
        return httpx.Response(200, content=payloads[request.url.params["path"]])
    http(handler)
    tools._chat_state["show"] = {"init": True, "pending": ["pending notice"]}
    events = []
    async def emit(event):
        events.append(event)
    result = await tools.show(list(payloads), __user__=USER, __chat_id__="show", __event_emitter__=emit)
    assert "pending notice" in result and all(path in result for path in payloads)
    assert "data:image" not in result
    attachments = [event["data"]["files"] for event in events if event["type"] == "files"]
    assert len(attachments) == 1
    for file, (path, data) in zip(attachments[0], payloads.items(), strict=True):
        assert file["type"] == "image" and file["name"] == path[1:]
        assert base64.b64decode(file["url"].split(",", 1)[1]) == data


@pytest.mark.parametrize("paths", ["/image", [1], None, [True]])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_show_rejects_invalid_types_before_io(tools, monkeypatch, paths):
    context = AsyncMock(side_effect=AssertionError("invalid show reached I/O"))
    monkeypatch.setattr(lathe, "_tool_context", context)
    result = await tools.show(paths, __event_emitter__=AsyncMock())
    assert result.startswith("Error:") and "paths" in result
    context.assert_not_called()


class _Tags(HTMLParser):
    def __init__(self, text):
        super().__init__()
        self.tags = []
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs), self.get_starttag_text()))


@pytest.mark.parametrize("html", [
    '<!doctype html><html><body><script>const secretData=[1,2,3];</script></body></html>',
    # Attempted breakout of the srcdoc attribute into the OWUI-origin frame.
    '<html><body>\'"></iframe><script>secretData=parent.localStorage</script>&quot;</body></html>',
])
@pytest.mark.story("shown-report-has-no-way-out")
async def test_show_html_runs_isolated_outside_model_result(tools, sandbox, http, html):
    def handler(request):
        assert (request.method, request.url.path) == ("GET", "/sb/files/download")
        return httpx.Response(200, content=html.encode())
    http(handler)
    tools._chat_state["html"] = {"init": True}
    emit = AsyncMock()
    result = await tools.show(["/report.html"], __user__=USER, __chat_id__="html", __event_emitter__=emit)
    assert "/report.html" in result and "secretData" not in result and "<script>" not in result
    embeds = [c.args[0] for c in emit.await_args_list if c.args[0]["type"] == "embeds"]
    assert not any(c.args[0]["type"] == "files" for c in emit.await_args_list)
    [wrapper] = embeds[0]["data"]["embeds"]
    # The OWUI-origin frame holds no script; the document is an opaque-origin child.
    outer = _Tags(wrapper).tags
    assert not any(tag == "script" for tag, _, _ in outer)
    [frame] = [attrs for tag, attrs, _ in outer if tag == "iframe"]
    assert frame["sandbox"] == "allow-scripts"
    # The CSP precedes all document content, so the document cannot preempt it.
    inner = frame["srcdoc"]
    tag, attrs, raw = _Tags(inner).tags[0]
    assert tag == "meta" and attrs["http-equiv"] == "Content-Security-Policy"
    assert "connect-src data: blob:" in attrs["content"] and "form-action 'none'" in attrs["content"]
    assert inner.replace(raw, "", 1) == html


@pytest.mark.parametrize("payload,status", [
    (b"\xff", 200), (b"https://unexpected.test", 200), (b"", 200),
    (b"<!doctype html>" + b" " * (8 * 1024 * 1024), 200), (b"missing", 404),
])
@pytest.mark.story("person-sees-without-agent")
async def test_show_bad_html_does_not_publish_prepared_images(tools, transport, payload, status):
    def handler(request):
        if request.url.params["path"] == "/image":
            return httpx.Response(200, content=PNG)
        return httpx.Response(status, content=payload)
    emit = AsyncMock()
    async with httpx.AsyncClient(transport=transport(handler)) as client:
        result = await lathe._core_show(tools.valves, "sb", client, paths=["/image", "/report.html"], emit=emit)
    assert result.startswith("Error:")
    emit.assert_not_called()


@pytest.mark.story("person-sees-without-agent")
async def test_show_requires_delivery_channel(tools):
    assert "event emitter" in await tools.show(["/image"])


@pytest.mark.parametrize("paths", [[], ["/image"] * 5, ["/image", "relative"], ["/image", "/bad"]])
@pytest.mark.story("person-sees-without-agent")
async def test_show_batch_failure_does_not_publish(tools, transport, paths):
    events = AsyncMock()
    def handler(request):
        return httpx.Response(200, content=PNG if request.url.params["path"] == "/image" else b"not an image")
    async with httpx.AsyncClient(transport=transport(handler)) as client:
        try:
            result = await lathe._core_show(tools.valves, "sb", client, paths=paths, emit=events)
        except lathe._ToolFailure:
            pass
        else:
            assert result.startswith("Error:")
    events.assert_not_called()


@pytest.mark.story("agent-sees-the-image", "agent-orients-once")
async def test_image_return_defers_notices_until_text_call(tools, sandbox, http):
    def handler(request):
        if request.url.path == "/sb/files/download":
            assert request.method == "GET" and request.url.params["path"] == "/image"
            return httpx.Response(200, content=PNG)
        assert (request.method, request.url.path) == ("POST", "/sb/processes")
        return httpx.Response(200, json=process("text result"))
    http(handler)
    tools._chat_state["a"] = {"init": True, "pending": ["pending notice"]}
    result = await tools.view("/image", __user__=USER, __chat_id__="a")
    assert result == "data:image/png;base64," + base64.b64encode(PNG).decode()
    assert await tools.read("/text", __user__=USER, __chat_id__="a") == "pending notice\n\ntext result"
    assert await tools.read("/text", __user__=USER, __chat_id__="a") == "text result"


@pytest.mark.parametrize("model", [
    {"architecture": {"input_modalities": ["text"]}, "info": {"meta": {"capabilities": {"vision": True}}}},
    {"info": {"meta": {"capabilities": {"vision": False}}}},
])
@pytest.mark.story("agent-sees-the-image")
async def test_text_model_view_refused_before_io(tools, monkeypatch, model):
    context = AsyncMock(side_effect=AssertionError("vision gate reached I/O"))
    monkeypatch.setattr(lathe, "_tool_context", context)
    result = await tools.view("/image", __metadata__={"model": model}, __model__={"architecture": {"input_modalities": ["image"]}})
    assert "does not accept image input" in result
    context.assert_not_called()


@pytest.mark.parametrize("tool,command,args,method,path,payload", [
    ("peek", "process.status", {"process": "dbus"}, "GET", "process/dbus/status", {}),
    ("peek", "process.logs", {"process": "x11vnc"}, "GET", "process/x11vnc/logs", {}),
    ("peek", "display.info", {}, "GET", "display/info", {}),
    ("peek", "display.windows", {}, "GET", "display/windows", {}),
    ("peek", "mouse.position", {}, "GET", "mouse/position", {}),
    ("peek", "accessibility.tree", {"scope": "pid", "pid": 123}, "GET", "a11y/tree",
     {"scope": "pid", "pid": "123", "maxDepth": "2"}),
    ("peek", "accessibility.find", {"name": "Submit", "states": ["visible"]}, "POST", "a11y/find",
     {"scope": "focused", "name": "Submit", "states": ["visible"], "nameMatch": "substring", "limit": 20}),
    ("poke", "start", {}, "POST", "start", {}),
    ("poke", "stop", {}, "POST", "stop", {}),
    ("poke", "process.restart", {"process": "wm"}, "POST", "process/wm/restart", {}),
    ("poke", "mouse.move", {"x": 5, "y": 6}, "POST", "mouse/move", {"x": 5, "y": 6}),
    ("poke", "mouse.click", {"x": 5, "y": 6}, "POST", "mouse/click",
     {"x": 5, "y": 6, "button": "left", "double": False}),
    ("poke", "mouse.drag", {"startX": 1, "startY": 2, "endX": 3, "endY": 4}, "POST", "mouse/drag",
     {"startX": 1, "startY": 2, "endX": 3, "endY": 4, "button": "left"}),
    ("poke", "mouse.scroll", {"x": 5, "y": 6, "direction": "up"}, "POST", "mouse/scroll",
     {"x": 5, "y": 6, "direction": "up", "amount": 1}),
    ("poke", "keyboard.type", {"text": "α\nHello"}, "POST", "keyboard/type", {"text": "α\nHello", "delay": 0}),
    ("poke", "keyboard.press", {"key": "c", "modifiers": ["ctrl"]}, "POST", "keyboard/key",
     {"key": "c", "modifiers": ["ctrl"]}),
    ("poke", "keyboard.hotkey", {"keys": "ctrl+l"}, "POST", "keyboard/hotkey", {"keys": "ctrl+l"}),
    ("poke", "accessibility.focus", {"id": "node"}, "POST", "a11y/node/focus", {"id": "node"}),
    ("poke", "accessibility.invoke", {"id": "node"}, "POST", "a11y/node/invoke", {"id": "node"}),
    ("poke", "accessibility.set_value", {"id": "node", "value": "abc"}, "POST", "a11y/node/value",
     {"id": "node", "value": "abc"}),
])
@pytest.mark.story("looking-never-acts")
async def test_computer_dispatch(tools, sandbox, http, tool, command, args, method, path, payload):
    calls = []
    def handler(request):
        assert request.headers["Authorization"] == "Bearer test-key"
        if (request.method, request.url.path) != (method, "/sb/computeruse/" + path):
            # The only other traffic is the running-display check.
            assert (request.method, request.url.path) == ("GET", "/sb/computeruse/process/xvfb/status")
            return httpx.Response(200, json={"processName": "xvfb", "running": True})
        calls.append(request)
        assert (dict(request.url.params) if method == "GET" else json.loads(request.content)) == payload
        return httpx.Response(200, json={"running": True, "canary": "observed-state"})
    http(handler)
    result = await getattr(tools, tool)(command, args, __user__=USER)
    assert "Error:" not in result
    assert len(calls) == 1
    if tool == "peek":
        assert "observed-state" in result


def fake_desktop(running, *, page_result=None, polls_down=0):
    """Toolbox responder for a desktop whose display starts on POST start."""
    state = {"running": running, "polls_down": polls_down, "log": [], "scripts": []}

    def handler(request):
        path = request.url.path.removeprefix("/sb")
        state["log"].append(f"{request.method} {path}")
        if path == "/processes":
            state["scripts"].append(argv_of(request)[2])
            return httpx.Response(200, json=process(json.dumps(page_result) + "\n"))
        name = re.fullmatch(r"/computeruse/process/(\w+)/status", path)
        if name:
            # v2 lists no process at all before the desktop's first start.
            if not state["running"]:
                return httpx.Response(404, json={"message": "no such process"})
            up = True
            if state["polls_down"]:
                state["polls_down"] -= 1
                up = False
            return httpx.Response(200, json={"processName": name[1], "running": up})
        if path == "/computeruse/status":
            return httpx.Response(200, json={"status": "active" if state["running"] else "inactive"})
        if path == "/computeruse/start":
            state["running"] = True
            return httpx.Response(200, json={"message": "started"})
        if path.startswith("/computeruse/screenshot"):
            return httpx.Response(200, content=PNG)
        # Input on a down display crashes Daytona's computer-use service.
        assert state["running"], f"{path} sent to a down desktop"
        return httpx.Response(200, json={"x": 1, "y": 2})

    state["handler"] = handler
    return state


@pytest.mark.parametrize("command,args", [
    ("mouse.click", {"x": 1, "y": 2}),
    ("keyboard.type", {"text": "hello"}),
    ("page.open", {"url": "https://example.org/"}),
])
@pytest.mark.story("looking-never-acts")
async def test_poke_starts_down_desktop_before_acting(tools, sandbox, http, clock, command, args):
    desktop = fake_desktop(False, polls_down=1, page_result={"ok": True, "text": "Opened."})
    http(desktop["handler"])
    result = await tools.poke(command, args, __user__=USER)
    assert "Error:" not in result and "started" in result
    log = desktop["log"]
    acted = log.index("POST /processes" if command.startswith("page.") else
                      "POST /computeruse/" + command.replace(".", "/"))
    assert log.index("POST /computeruse/start") < acted
    # The action waited for both the display and the session after start.
    assert "GET /computeruse/process/wm/status" in log[log.index("POST /computeruse/start"):acted]
    if command.startswith("page."):
        assert '"launch": true' in desktop["scripts"][0]


@pytest.mark.parametrize("command,args", [
    ("mouse.click", {"x": 1, "y": 2}),
    ("page.eval", {"js": "1 + 1"}),
])
@pytest.mark.story("looking-never-acts")
async def test_poke_reuses_running_desktop_without_start(tools, sandbox, http, command, args):
    desktop = fake_desktop(True, page_result={"ok": True, "text": "Result: 2"})
    http(desktop["handler"])
    result = await tools.poke(command, args, __user__=USER)
    assert "Error:" not in result and "started" not in result
    assert "POST /computeruse/start" not in desktop["log"]


@pytest.mark.parametrize("command,args", [
    ("status", {}), ("screenshot", {}), ("mouse.position", {}), ("display.info", {}),
    ("accessibility.tree", {}), ("page.list", {}), ("page.text", {"selector": "main"}),
    ("page.wait", {"gone": "Just a moment", "timeout": 30}),
])
@pytest.mark.story("looking-never-acts")
async def test_peek_never_starts_or_touches_a_down_display(tools, sandbox, http, command, args):
    desktop = fake_desktop(False, page_result={"ok": True, "text": "No shared browser is running."})
    http(desktop["handler"])
    result = await tools.peek(command, args, __user__=USER)
    assert not any(entry.startswith("POST /computeruse") for entry in desktop["log"])
    assert all("/process" in e or e.endswith("/computeruse/status") for e in desktop["log"])
    if command.startswith("page."):
        assert '"launch": false' in desktop["scripts"][0]
    elif command == "status":
        assert "Desktop is down" in result and "poke starts it" in result
        assert "Running: none." in result
    else:
        assert result.startswith("Error:") and "desktop is down" in result


@pytest.mark.parametrize("tool,command", [
    (tool, command) for tool, registry in (("peek", lathe._PEEK_COMMANDS), ("poke", lathe._POKE_COMMANDS))
    for command in registry])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_argument_errors_teach_the_command_signature(tools, monkeypatch, tool, command):
    monkeypatch.setattr(lathe, "_ensure_sandbox", AsyncMock(side_effect=AssertionError("reached I/O")))
    result = await getattr(tools, tool)(command, {"seconds": 5}, __user__=USER)
    signature = f"{command} args: {lathe._arg_signature(command)}"
    assert result.startswith("Error:") and signature in result and "\n" not in signature
    for name in lathe._COMPUTER_MODELS[command].model_fields:
        assert name in signature


@pytest.mark.parametrize("command,args,expected", [
    ("page.wait", {"seconds": 5, "timeout": 45, "tab": 7},
     ["seconds", "timeout", "tab", "timeout?: int 1-30 = 10", "exactly one of text/selector/url/gone"]),
    ("page.wait", {"timeout": 5}, ["page.wait requires exactly one", "page.wait args: {text?: str"]),
    ("page.eval", {"expr": "1"}, ["expr", "js: Field required", "page.eval args: {js: str"]),
    ("page.save", {"url": "https://example.org/p.pdf"}, ["path: Field required", "path: absolute path"]),
    ("page.save", {"path": "/tmp/p.pdf", "url": "https://example.org/p.pdf", "format": "pdf"},
     ["at most one of url, format"]),
])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_argument_errors_report_every_field(tools, monkeypatch, command, args, expected):
    monkeypatch.setattr(lathe, "_ensure_sandbox", AsyncMock(side_effect=AssertionError("reached I/O")))
    tool = "peek" if command in lathe._PEEK_COMMANDS else "poke"
    result = await getattr(tools, tool)(command, args, __user__=USER)
    assert result.startswith("Error:")
    for text in expected:
        assert text in result


@pytest.mark.story("decision-time-schema-sufficient")
def test_decision_time_descriptions_carry_browser_signatures():
    for method, registry in (("peek", lathe._PEEK_COMMANDS), ("poke", lathe._POKE_COMMANDS)):
        # Open WebUI sends the docstring up to the first :param as the live
        # description; signatures must be there, not in stored :param text.
        doc = re.split(":(param|return)", inspect.getdoc(getattr(lathe.Tools, method)), maxsplit=1)[0]
        for command in registry:
            if command.startswith("page."):
                assert f"{command} {lathe._arg_signature(command)}" in doc
        assert len(doc) < 2000


@pytest.mark.story("computer-use-off-when-unfit")
async def test_computer_use_off_refuses_before_io_and_leaves_the_manuals(module, monkeypatch):
    context = AsyncMock(side_effect=AssertionError("turned-off computer use reached I/O"))
    monkeypatch.setattr(module, "_tool_context", context)
    tools = module.Tools()
    tools.valves = tools.Valves(allow_computer_use=False)
    for result in (await tools.peek("page.list"), await tools.poke("page.open", {"url": "https://example.org"}),
                   await tools.expose("vnc", "private"), await tools.lathe("computer")):
        assert result.startswith("Error:") and "turned off" in result
    context.assert_not_called()
    overview, services = await tools.lathe(), await tools.lathe("services")
    assert "peek(" not in overview and "poke(" not in overview and '"computer"' not in overview
    assert 'poke(command="start")' not in services
    assert "computer" not in await tools.lathe("nonexistent")
    # HTTP previews are unaffected.
    assert (await tools.expose("http:8000", "nope")).startswith("Error: access must be")
    # Valves mutated in place (no assignment hook) still refuse at call time.
    mutated = module.Tools()
    mutated.valves.allow_computer_use = False
    for result in (await mutated.peek("page.list"), await mutated.poke("page.list"),
                   await mutated.expose("vnc", "private")):
        assert result.startswith("Error:") and "turned off" in result
    context.assert_not_called()


@pytest.mark.story("computer-use-off-when-unfit", "decision-time-schema-sufficient")
async def test_open_webui_request_path_shrinks_computer_descriptions_live(module):
    # As in Open WebUI's get_tools: the parameter schema was stored at install
    # from a fresh instance; each request assigns valves, then reads the
    # description from the live method's docstring up to the first :param.
    def description(tools, name):
        return re.split(":(param|return)", getattr(tools, name).__doc__, maxsplit=1)[0]
    installed = module.Tools()
    full = {name: description(installed, name) for name in ("peek", "poke")}
    params = {name: list(inspect.signature(getattr(installed, name)).parameters) for name in full}
    installed.valves = installed.Valves(allow_computer_use=False)
    for name in full:
        live = getattr(installed, name)
        assert len(description(installed, name)) < len(full[name]) / 4
        assert "page.open" not in description(installed, name)
        assert list(inspect.signature(live).parameters) == params[name]  # stored schema still binds
        typing.get_type_hints(live)
        assert (await live(command="page.list", __user__=USER)).startswith("Error:")
    installed.valves = installed.Valves()
    assert {name: description(installed, name) for name in full} == full
    assert "parameter 'command'" in await installed.peek(7)  # the real tool again, validating


class FakeCDPSession:
    """Answers the page script's CDP calls; unexpected calls fail the test."""
    def __init__(self, content_type, served=b"%PDF-1.7 served bytes"):
        self.content_type, self.served, self.calls = content_type, served, []

    def value(self, expression, timeout=30):
        self.calls.append(expression[:40])
        if expression == "document.contentType":
            return self.content_type
        if expression == "location.href":
            return "https://example.org/paper.pdf"
        if expression == "document.documentElement.outerHTML":
            return "<html>page</html>"
        if expression.startswith("(async (u, limit)"):
            return {"status": 200, "type": "application/pdf", "data": base64.b64encode(self.served).decode()}
        raise AssertionError(f"unexpected evaluation {expression[:60]}")

    def call(self, method, params=None, timeout=30):
        self.calls.append(method)
        if method == "Page.printToPDF":
            return {"data": base64.b64encode(b"%PDF-printed").decode()}
        if method == "Page.captureSnapshot":
            return {"data": "MIME-Version: 1.0"}
        raise AssertionError(f"unexpected CDP call {method}")


@pytest.fixture
def page_script():
    namespace = {}
    exec(compile(lathe._PAGE_SCRIPT, "page_script", "exec"), namespace)
    return namespace


@pytest.mark.parametrize("content_type,name,fmt,written,error", [
    ("text/html", "page.pdf", None, b"%PDF-printed", None),
    ("text/html", "page.HTM", None, b"<html>page</html>", None),
    ("text/html", "page.mht", None, b"MIME-Version: 1.0", None),
    ("text/html", "page.bin", "html", b"<html>page</html>", None),
    ("text/html", "page", None, None, "cannot tell the format"),
    ("application/pdf", "paper.pdf", None, b"%PDF-1.7 served bytes", None),
    ("application/pdf", "paper", "pdf", b"%PDF-1.7 served bytes", None),
    ("application/pdf", "paper.html", "html", None, "has no html form"),
])
@pytest.mark.story("web-results-saved-whole")
def test_page_save_mode_selection(page_script, tmp_path, content_type, name, fmt, written, error):
    session = FakeCDPSession(content_type)
    args = {"path": str(tmp_path / name), **({"format": fmt} if fmt else {})}
    if error:
        with pytest.raises(page_script["Fail"], match=error):
            page_script["page_save"](session, {}, args)
        assert not (tmp_path / name).exists()
        return
    result = page_script["page_save"](session, {}, args)
    assert (tmp_path / name).read_bytes() == written and str(len(written)) in result
    # Chromium's PDF viewer must never be printed.
    assert ("Page.printToPDF" in session.calls) is (content_type == "text/html" and written == b"%PDF-printed")


class NodeDOMSession:
    """Evaluates the page script's real JavaScript in Node against a stub DOM.
    Each evaluation of a condition advances to the next page state."""
    def __init__(self, *pages):
        self.pages, self.evaluations = list(pages), 0

    def value(self, expression, timeout=30):
        title, body, frames = self.pages[min(self.evaluations, len(self.pages) - 1)]
        self.evaluations += 1
        stub = ("globalThis.document = {title: %s, body: {innerText: %s}, "
                "querySelectorAll: () => %s.map(src => ({src}))};"
                "globalThis.location = {href: 'https://example.org/'};"
                % (json.dumps(title), json.dumps(body), json.dumps(list(frames))))
        out = subprocess.run(["node", "-e", stub + "process.stdout.write(JSON.stringify(eval("
                              + json.dumps(expression) + ")))"],
                             capture_output=True, text=True, check=True, timeout=30).stdout
        return json.loads(out)

    def where(self, target):
        return "Tab"


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="Node evaluates the page JavaScript")
CLOUDFLARE = ("Just a moment...", "example.org\nPerforming security verification\nRay ID", [])


@needs_node
@pytest.mark.parametrize("pages,kind,want,expected", [
    # Cloudflare names its interstitial only in the title: it is present, not gone.
    ([CLOUDFLARE], "gone", "just a moment", "Timed out"),
    ([CLOUDFLARE], "text", "Just a Moment", "Condition met (text)"),
    ([("Paper", "Abstract", [])], "gone", "just a moment", "Already absent at the first check"),
    ([CLOUDFLARE, CLOUDFLARE, ("Paper", "Abstract", [])], "gone", "just a moment", "Condition met (gone)"),
])
@pytest.mark.story("failure-never-looks-like-success")
def test_page_wait_matches_title_and_reports_absent_text(page_script, monkeypatch, pages, kind, want, expected):
    now = [0.0]
    monkeypatch.setitem(page_script, "time", SimpleNamespace(
        monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s)))
    result = page_script["page_wait"](NodeDOMSession(*pages), {}, {kind: want, "timeout": 1})
    assert expected in result
    if "Already absent" in expected:
        assert "Condition met" not in result


@needs_node
@pytest.mark.parametrize("page,challenge", [
    (CLOUDFLARE, True),
    (("Just a moment...", "", []), True),
    (("Sign in", "Please wait", ["https://challenges.cloudflare.com/cdn-cgi/challenge-platform/x"]), True),
    (("Paper", "Abstract", ["https://www.youtube.com/embed/x"]), False),
])
@pytest.mark.story("login-without-password-in-chat")
def test_challenge_notice_detects_cloudflare_and_carries_handoff(page_script, page, challenge):
    note = page_script["challenge_note"](NodeDOMSession(page))
    assert bool(note) is challenge
    if challenge:
        assert 'expose(target="vnc", access="private")' in note and "page.wait" in note


def node_eval(stub, expression):
    """Awaits one page-script expression in Node after a stub prelude; returns
    its value and whatever the stub recorded in globalThis.log."""
    out = subprocess.run(["node", "-e", "globalThis.log = [];" + stub + "Promise.resolve(eval("
                          + json.dumps(expression) + ")).then(value => process.stdout.write("
                          "JSON.stringify({value, log: globalThis.log})))"],
                         capture_output=True, text=True, check=True, timeout=30).stdout
    return json.loads(out)


class NodeClickSession:
    """Runs the shipped click resolver against a small element tree in Node."""
    def __init__(self, elements, covered=False, hit_index=None):
        self.elements, self.covered, self.calls, self.dom_log = elements, covered, [], []
        self.hit_index = hit_index

    def value(self, expression, timeout=30):
        stub = r"""
const specs = ELEMENTS;
const nodes = specs.map((s, i) => ({
  ...s, tagName: (s.tag || 'button').toUpperCase(),
  getAttribute(name) { return (s.attrs || {})[name] || null; },
  getBoundingClientRect() { return {left: i * 100, top: 0, width: s.hidden ? 0 : 80, height: 20}; },
  scrollIntoView() { log.push(['scroll', s.id]); },
  contains(other) { for (let n = other; n; n = n.parent) if (n === this) return true; return false; },
  closest() { for (let n = this; n; n = n.parent) if (n.clickable !== false) return n; return null; },
  querySelectorAll() { return nodes.filter(n => n !== this && this.contains(n)); }
}));
nodes.forEach((n, i) => n.parent = specs[i].parent === undefined ? null : nodes[specs[i].parent]);
globalThis.getComputedStyle = el => ({visibility: 'visible', display: 'block'});
globalThis.document = {
  querySelectorAll(sel) { return nodes.filter(n => sel.startsWith('#') ? n.id === sel.slice(1)
    : sel === 'button' ? n.tagName === 'BUTTON' : n.clickable !== false); },
  elementFromPoint(x) { return COVERED === 'outside' ? null : COVERED === 'ancestor'
    ? {contains() { return true; }} : COVERED
    ? {parent: null, contains() { return false; }} : nodes[HIT === null ? Math.floor(x / 100) : HIT]; }
};
""".replace("ELEMENTS", json.dumps(self.elements)).replace("COVERED", json.dumps(self.covered)).replace(
            "HIT", json.dumps(self.hit_index))
        result = node_eval(stub, expression)
        self.dom_log.extend(result["log"])
        return result["value"]

    def call(self, method, params=None, timeout=30):
        assert method == "Input.dispatchMouseEvent", method
        self.calls.append(params)
        return {}

    def settle(self, timeout=15):
        return True


@needs_node
@pytest.mark.parametrize("args,elements", [
    ({"text": "Hi"}, [{"innerText": "Archived"}, {"innerText": "History"}]),
    ({"text": "Save"}, [{"innerText": "Save"}, {"innerText": "Save"}]),
    ({"selector": "button"}, [{"innerText": "Keep"}, {"innerText": "Delete"}]),
    ({"text": "Hi"}, [
        {"innerText": "Hi online"}, {"tag": "span", "innerText": "Hi", "parent": 0, "clickable": False},
        {"innerText": "Hi offline"}, {"tag": "span", "innerText": "Hi", "parent": 2, "clickable": False},
    ]),
])
@pytest.mark.story("input-refuses-ambiguity")
def test_page_click_refuses_ambiguity_before_scroll_or_input(page_script, args, elements):
    session = NodeClickSession(elements)
    with pytest.raises(page_script["Fail"], match="ambiguous click: 2.*no input sent.*unique CSS selector") as error:
        page_script["page_click"](session, {}, args)
    assert "Candidates" in str(error.value)
    assert session.calls == [] and session.dom_log == []


@needs_node
@pytest.mark.parametrize("args,elements,index", [
    ({"text": "Save"}, [{"innerText": "Save draft"}, {"innerText": "Save"}], 1),
    ({"text": "draft"}, [{"innerText": "Save draft"}, {"innerText": "Publish"}], 0),
    ({"selector": "#keep"}, [{"id": "keep", "innerText": "Keep"}, {"innerText": "Delete"}], 0),
    # Regression: a title span must beat unrelated fuzzy matches such as Archived.
    ({"text": " hi "}, [
        {"innerText": "Archived"}, {"id": "session", "innerText": "Hi online"},
        {"tag": "span", "innerText": "Hi", "parent": 1, "clickable": False},
    ], 1),
    # Two exact descendants of one clickable element are one target, not two.
    ({"text": "Hi"}, [
        {"innerText": "Hi Hi online"},
        {"tag": "span", "innerText": "Hi", "parent": 0, "clickable": False},
        {"tag": "span", "innerText": "Hi", "parent": 0, "clickable": False},
    ], 0),
    # Hidden matches do not make a visible target ambiguous.
    ({"text": "Save"}, [{"innerText": "Save", "hidden": True}, {"innerText": "Save"}], 1),
    # An outer clickable card must not also claim its nested control's title.
    ({"text": "Hi"}, [
        {"innerText": "Archived"}, {"tag": "div", "innerText": "Hi online Remove"},
        {"innerText": "Hi online", "parent": 1},
        {"tag": "span", "innerText": "Hi", "parent": 2, "clickable": False},
    ], 2),
])
@pytest.mark.story("input-refuses-ambiguity")
def test_page_click_uses_one_unambiguous_target(page_script, args, elements, index):
    session = NodeClickSession(elements)
    result = page_script["page_click"](session, {}, args)
    assert result.startswith("Clicked")
    assert [call["type"] for call in session.calls] == ["mouseMoved", "mousePressed", "mouseReleased"]
    assert all(call["x"] == index * 100 + 40 for call in session.calls)


@needs_node
@pytest.mark.parametrize("covered", [True, "outside", "ancestor"])
@pytest.mark.story("input-refuses-ambiguity")
def test_page_click_refuses_covered_target_before_input(page_script, covered):
    session = NodeClickSession([{"innerText": "Save"}], covered=covered)
    with pytest.raises(page_script["Fail"], match="target centre is covered.*no input sent"):
        page_script["page_click"](session, {}, {"text": "Save"})
    assert session.calls == []


@needs_node
@pytest.mark.story("input-refuses-ambiguity")
def test_page_click_refuses_nested_control_at_target_centre(page_script):
    session = NodeClickSession([
        {"tag": "div", "innerText": "Hi Delete"},
        {"tag": "span", "innerText": "Hi", "parent": 0, "clickable": False},
        {"innerText": "Delete", "parent": 0},
    ], hit_index=2)
    with pytest.raises(page_script["Fail"], match="no input sent"):
        page_script["page_click"](session, {}, {"text": "Hi"})
    assert session.calls == []


class NodeFieldSession:
    """One element under a selector; Node runs the page script's JavaScript
    against it and CDP input applies the field's own transform to the text."""
    def __init__(self, element, accepts=lambda text: text):
        self.element, self.accepts, self.calls = dict(element), accepts, []

    def value(self, expression, timeout=30):
        stub = ("const state = %s; const el = Object.assign(state, {focus() { document.activeElement = el; },"
                "select() {}, scrollIntoView() {}, matches: q => q === ':disabled' && !!state.fieldsetDisabled});"
                "globalThis.document = {activeElement: null, querySelector: () => el,"
                "createRange: () => ({selectNodeContents() {}})};"
                "globalThis.getSelection = () => ({removeAllRanges() {}, addRange() {}});"
                % json.dumps(self.element))
        return node_eval(stub, expression)["value"]

    def call(self, method, params=None, timeout=30):
        self.calls.append(method)
        if method == "Input.insertText":
            key = "value" if self.element["tagName"] in ("INPUT", "TEXTAREA") else "innerText"
            self.element[key] = self.accepts(params["text"])
            return {}
        if method == "Input.dispatchKeyEvent":
            return {}
        raise AssertionError(f"unexpected CDP call {method}")

    def settle(self, timeout=15):
        return True


@needs_node
@pytest.mark.parametrize("element,error", [
    ({"tagName": "INPUT", "type": "text", "value": "old"}, None),
    ({"tagName": "TEXTAREA", "value": ""}, None),
    ({"tagName": "DIV", "isContentEditable": True, "innerText": "old"}, None),
    ({"tagName": "INPUT", "type": "text", "readOnly": True}, "is read-only"),
    ({"tagName": "TEXTAREA", "disabled": True}, "is disabled"),
    ({"tagName": "INPUT", "type": "text", "fieldsetDisabled": True}, "is disabled"),
    ({"tagName": "BUTTON", "type": "submit"}, "is not a text field"),
    ({"tagName": "INPUT", "type": "checkbox"}, "type checkbox"),
])
@pytest.mark.story("input-refuses-ambiguity")
def test_page_type_rejects_non_editable_targets_before_input(page_script, element, error):
    # Every element here accepts focus: focus alone must not count as editable.
    session = NodeFieldSession(element)
    args = {"selector": "#q", "text": "typed value", "submit": True}
    if error:
        with pytest.raises(page_script["Fail"], match=error):
            page_script["page_type"](session, {}, args)
        assert session.calls == []
        return
    result = page_script["page_type"](session, {}, args)
    assert "Replaced" in result and "pressed Enter" in result
    assert session.calls == ["Input.insertText", "Input.dispatchKeyEvent", "Input.dispatchKeyEvent"]


@needs_node
@pytest.mark.story("input-refuses-ambiguity")
def test_page_type_reports_altered_field_and_withholds_enter(page_script):
    # An input mask keeps three characters: the result must not claim success.
    session = NodeFieldSession({"tagName": "INPUT", "type": "text", "value": ""}, accepts=lambda t: t[:3])
    with pytest.raises(page_script["Fail"], match="holds 3 characters, not the 11.*Enter was not pressed"):
        page_script["page_type"](session, {}, {"selector": "#q", "text": "typed value", "submit": True})
    assert "Input.dispatchKeyEvent" not in session.calls


class NodeFetchSession:
    """Runs the page script's fetch in Node against a streamed body of
    `total` bytes (None: endless) that records how much was pulled."""
    def __init__(self, total, length_header=None):
        self.total, self.length_header, self.log = total, length_header, None

    def value(self, expression, timeout=30):
        headers = {"content-type": "application/pdf"}
        if self.length_header is not None:
            headers["content-length"] = str(self.length_header)
        stub = ("let sent = 0; const total = %s;"
                "globalThis.fetch = async () => new Response(new ReadableStream({"
                "pull(c) { const n = total === null ? 256 : Math.min(256, total - sent);"
                "  if (n <= 0) return c.close(); sent += n; log.push(['pulled', sent]);"
                "  c.enqueue(new Uint8Array(n).fill(65)); },"
                "cancel() { log.push(['cancelled', sent]); }}), {status: 200, headers: %s});"
                % (json.dumps(self.total), json.dumps(headers)))
        result = node_eval(stub, expression)
        self.log = result["log"]
        return result["value"]

    def call(self, method, params=None, timeout=30):
        raise AssertionError(f"unexpected CDP call {method}")


@needs_node
@pytest.mark.parametrize("total,length_header,saved", [
    (1000, None, True),
    (None, None, False),        # endless body: must stop reading at the limit
    (1000, 5000, False),        # declared too large: refused before reading
])
@pytest.mark.story("web-results-saved-whole")
def test_page_save_fetch_streams_and_stops_at_limit(page_script, monkeypatch, total, length_header, saved):
    monkeypatch.setitem(page_script, "SAVE_LIMIT", 2048)
    session = NodeFetchSession(total, length_header)
    if saved:
        status, ctype, data = page_script["fetch_resource"](session, "https://example.org/x.pdf")
        assert (status, ctype, data) == (200, "application/pdf", b"A" * 1000)
        return
    with pytest.raises(page_script["Fail"], match="exceeds the 64 MiB save limit"):
        page_script["fetch_resource"](session, "https://example.org/x.pdf")
    pulled = max([n for kind, n in session.log if kind == "pulled"], default=0)
    # Streams may pull a chunk or two ahead of the reader; never the whole body.
    assert pulled <= 2048 + 4 * 256 and ["cancelled", pulled] in session.log


@pytest.mark.parametrize("tool,command,right", [
    ("peek", "page.open", "poke"), ("peek", "page.click", "poke"), ("peek", "mouse.click", "poke"),
    ("poke", "page.text", "peek"), ("poke", "page.list", "peek"), ("poke", "screenshot", "peek"),
])
@pytest.mark.story("misuse-refused-with-the-fix", "stale-schema-tolerated")
async def test_wrong_tool_errors_name_the_right_call(tools, monkeypatch, tool, command, right):
    monkeypatch.setattr(lathe, "_ensure_sandbox", AsyncMock(side_effect=AssertionError("reached I/O")))
    result = await getattr(tools, tool)(command, {}, __user__=USER)
    assert result.startswith("Error:") and f'{right}(command="{command}"' in result


@pytest.mark.story("upstream-failure-legible")
async def test_page_poke_survives_dead_computer_use_service(tools, sandbox, http):
    # Chromium does not depend on Daytona's crashed plugin; desktop input does.
    log = []
    def handler(request):
        log.append(request.url.path)
        if request.url.path == "/sb/processes":
            return httpx.Response(200, json=process(json.dumps({"ok": True, "text": "Opened."})))
        return httpx.Response(500, json={"message": "internal server error: connection is shut down"})
    http(handler)
    result = await tools.poke("page.open", {"url": "https://example.org/"}, __user__=USER)
    assert "Opened." in result and "connection is shut down" in result
    assert "/sb/computeruse/start" not in log
    result = await tools.poke("mouse.click", {"x": 1, "y": 2}, __user__=USER)
    assert result.startswith("Error:") and "/sb/computeruse/mouse/click" not in log


@pytest.mark.story("login-without-password-in-chat", "person-sees-the-desktop")
async def test_live_view_offer_follows_first_page_poke_once_per_chat(tools, monkeypatch, http):
    # Real per-chat initialization owns the state the offer is recorded in.
    monkeypatch.setattr(lathe, "_ensure_sandbox", AsyncMock(return_value=("sb", None)))
    http(fake_desktop(True, page_result={"ok": True, "text": "Opened."})["handler"])
    offer = 'expose(target="vnc", access="private")'
    desktop = await tools.poke("mouse.click", {"x": 1, "y": 2}, __user__=USER, __chat_id__="a")
    first = await tools.poke("page.open", {"url": "https://example.org/"}, __user__=USER, __chat_id__="a")
    again = await tools.poke("page.eval", {"js": "1"}, __user__=USER, __chat_id__="a")
    other = await tools.poke("page.open", {"url": "https://example.org/"}, __user__=USER, __chat_id__="b")
    assert offer not in desktop and offer not in again
    assert offer in first and offer in other
    # Context follows the page's own result so the result still opens with it.
    assert first.index("Opened.") < first.index(offer)


@pytest.mark.story("told-what-was-lost")
async def test_stop_warns_about_input_after_restart(tools, sandbox, http):
    http(fake_desktop(True)["handler"])
    result = await tools.poke("stop", __user__=USER)
    assert "crashes" in result and "stopped and woken" in result


@pytest.mark.story("looking-never-acts")
async def test_status_reports_running_processes(tools, sandbox, http):
    http(fake_desktop(True)["handler"])
    result = await tools.peek("status", __user__=USER)
    assert result.startswith("Desktop is active.") and "xvfb, wm, x11vnc, dbus" in result


@pytest.mark.parametrize("command,args,message,shown", [
    ("keyboard.press", {"key": "KP_Enter"}, 'unsupported key "KP_Enter"; see the docs', 'unsupported key "KP_Enter"'),
    ("keyboard.type", {"text": "secret-input-value"}, "cannot type secret-input-value now", "cannot type [typed text] now"),
    ("keyboard.type", {"text": "secret-input-value"}, "cannot type 'secret-inp...'", "cannot type '[typed text]...'"),
    ("accessibility.set_value", {"id": "n", "value": "hunter"}, "bad value hunter", None),
    ("mouse.click", {"x": 1, "y": 2}, "x" * 2000, "x" * 300 + "..."),
])
@pytest.mark.story("upstream-failure-legible", "credentials-stay-server-side")
async def test_computer_errors_pass_provider_message_bounded_and_redacted(tools, sandbox, http, command, args, message, shown):
    calls = []
    def handler(request):
        if request.url.path.endswith("/process/xvfb/status"):
            return httpx.Response(200, json={"running": True})
        calls.append(request)
        return httpx.Response(500, json={"statusCode": 500, "message": message, "source": "DAYTONA_DAEMON"})
    http(handler)
    result = await tools.poke(command, args, __user__=USER)
    assert result.startswith("Error: computer command failed (HTTP 500)") and "bash with DISPLAY=:99" in result
    for field in ("text", "value"):
        if field in args:
            assert args[field][:8] not in result
    assert (shown in result) if shown else ("hunter" not in result)
    assert "x" * 301 not in result
    assert len(calls) == 1


@pytest.mark.story("credentials-stay-server-side")
async def test_browser_script_errors_are_redacted(tools, sandbox, http):
    desktop = fake_desktop(True, page_result={
        "ok": False, "text": "JavaScript error: ReferenceError: secretFunctionName is not defined"})
    http(desktop["handler"])
    result = await tools.poke("page.eval", {"js": "secretFunctionName()"}, __user__=USER)
    assert result.startswith("Error: page.eval failed: JavaScript error: ReferenceError: [typed text]")
    assert "secretFunction" not in result


@pytest.mark.parametrize("text,message,expected", [
    ("Hi", 'ambiguous click: 2 visible matches; no input sent. Candidates: <button> "History"',
     "ambiguous click; no input sent. Use a unique CSS selector."),
    ("a", "target centre is covered or outside the viewport; no input sent.", "target is covered; no input sent."),
])
@pytest.mark.story("input-refuses-ambiguity")
async def test_click_refusal_steering_survives_short_text_redaction(tools, sandbox, http, text, message, expected):
    desktop = fake_desktop(True, page_result={"ok": False, "text": message})
    http(desktop["handler"])
    result = await tools.poke("page.click", {"text": text}, __user__=USER)
    assert expected in result
    assert "History" not in result


@pytest.mark.parametrize("tool,command,args", [
    ("peek", "start", {}), ("peek", "mouse.click", {"x": 1, "y": 2}),
    ("poke", "screenshot", {}), ("poke", "display.info", {}),
    ("peek", "../process/execute", {}), ("poke", "unknown", {}),
    ("poke", "start", {"command": "secret-input"}),
    ("poke", "keyboard.type", {"text": 7}),
    ("poke", "keyboard.press", {"key": "c", "modifiers": [7]}),
    ("poke", "mouse.click", {"x": True, "y": 2}),
    ("poke", "mouse.click", {"x": "1", "y": 2}),
    ("poke", "mouse.click", {"x": -1, "y": 2}),
    ("poke", "mouse.click", {"x": 1, "y": 2, "double": "false"}),
    ("poke", "mouse.down", {"x": 1}),
    ("poke", "keyboard.type", {"text": "x" * 16385}),
    ("peek", "screenshot", {"region": {"x": 0, "y": 0, "width": False, "height": 20}}),
    ("peek", "screenshot.compressed", {"scale": 0.5}),
    ("peek", "process.status", {"process": "at-spi"}),
    ("poke", "page.list", {}), ("peek", "page.open", {"url": "https://example.org/"}),
    ("poke", "page.open", {"url": "javascript:alert(1)"}),
    ("poke", "page.open", {"url": "https://example.org/", "tab": "abcd", "newTab": True}),
    ("poke", "page.open", {"url": "https://example.org/", "tab": "../json/close"}),
    ("poke", "page.click", {}),
    ("poke", "page.click", {"text": "Save", "selector": "button"}),
    ("poke", "page.type", {"text": "secret-input"}),
    ("poke", "page.type", {"selector": "#q", "text": "secret-input", "submit": "true"}),
    ("poke", "page.save", {"path": "paper.pdf", "format": "pdf"}),
    ("poke", "page.save", {"path": "/tmp/paper.pdf", "format": "docx"}),
    ("poke", "page.save", {"path": "/tmp/paper.pdf", "format": "pdf", "url": "https://example.org/p.pdf"}),
    ("poke", "page.save", {"path": "/tmp/paper.pdf", "url": "file:///etc/passwd"}),
    ("poke", "page.save", {"path": "/tmp/paper.png", "format": "png"}),
    ("poke", "page.eval", {"js": 7}),
    ("poke", "page.wait", {"text": "ready"}),
    ("peek", "page.wait", {}),
    ("peek", "page.wait", {"text": "ready", "gone": "Just a moment"}),
    ("peek", "page.wait", {"selector": "#q", "url": "/done"}),
    ("peek", "page.wait", {"text": "ready", "timeout": 31}),
    ("peek", "page.wait", {"text": "ready", "timeout": 0}),
    ("peek", "page.wait", {"text": "ready", "timeout": 2.5}),
    ("peek", "page.wait", {"text": ""}),
    ("peek", "page.text", {"maxChars": True}),
    ("peek", "page.text", {"maxChars": 10_000_000}),
    ("peek", "accessibility.tree", {"scope": "pid"}),
    ("peek", "accessibility.tree", {"pid": 10}),
    ("peek", "accessibility.find", {"states": [1]}),
    ("poke", "process.restart", {"process": "../../execute"}),
    ("peek", 12, {}), ("poke", "start", []),
])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_computer_rejects_misuse_before_io(tools, monkeypatch, tool, command, args):
    ensure = AsyncMock(side_effect=AssertionError("invalid command reached provisioning"))
    monkeypatch.setattr(lathe, "_ensure_sandbox", ensure)
    result = await getattr(tools, tool)(command, args, __user__=USER)
    assert result.startswith("Error:") and "secret-input" not in result
    ensure.assert_not_called()


@pytest.mark.parametrize("encoding", ["raw", "json", "pascal"])
@pytest.mark.parametrize("compressed,region", [(False, False), (False, True), (True, False), (True, True)])
@pytest.mark.story("agent-sees-the-image")
async def test_computer_screenshot_byte_exact(tools, sandbox, http, encoding, compressed, region):
    args = {"showCursor": True}
    if compressed:
        args.update(format="png", quality=90)
    if region:
        args["region"] = {"x": 10, "y": 20, "width": 30, "height": 40}
    def handler(request):
        if request.url.path.endswith("/process/xvfb/status"):
            return httpx.Response(200, json={"running": True})
        suffix = "screenshot" + ("/region" if region else "") + ("/compressed" if compressed else "")
        assert request.method == "GET" and request.url.path == "/sb/computeruse/" + suffix
        expected = {"showCursor": "true"}
        if compressed:
            expected.update(format="png", quality="90")
        if region:
            expected.update(x="10", y="20", width="30", height="40")
        assert dict(request.url.params) == expected
        if encoding == "raw":
            return httpx.Response(200, content=PNG)
        return httpx.Response(200, json={"Screenshot" if encoding == "pascal" else "screenshot": base64.b64encode(PNG).decode()})
    http(handler)
    tools._chat_state["screen"] = {"init": True, "pending": ["deferred notice"]}
    result = await tools.peek("screenshot.compressed" if compressed else "screenshot", args,
                              __user__=USER, __chat_id__="screen")
    assert result == "data:image/png;base64," + base64.b64encode(PNG).decode()
    http(fake_desktop(True)["handler"])
    text = await tools.peek("status", __user__=USER, __chat_id__="screen")
    assert "deferred notice" in text


@pytest.mark.story("agent-sees-the-image")
async def test_computer_vision_gate_is_image_only(tools, sandbox, http, monkeypatch):
    context = AsyncMock(side_effect=AssertionError("nonvision image reached I/O"))
    with monkeypatch.context() as m:
        m.setattr(lathe, "_tool_context", context)
        result = await tools.peek("screenshot", __metadata__={"model": {"architecture": {"input_modalities": ["text"]}}},
                                  __model__={"architecture": {"input_modalities": ["image"]}})
        assert "vision-capable" in result
        context.assert_not_called()
    http(fake_desktop(True)["handler"])
    result = await tools.peek("status", __model__={"info": {"meta": {"capabilities": {"vision": False}}}}, __user__=USER)
    assert "active" in result


@pytest.mark.parametrize("failure", ["http", "timeout", "redirect", "bad-image", "oversize", "bad-json"])
@pytest.mark.story("upstream-failure-legible")
async def test_computer_failures_are_bounded_redacted_and_not_retried(tools, sandbox, http, failure):
    calls = []
    def handler(request):
        if request.url.path.endswith("/process/xvfb/status"):
            return httpx.Response(200, json={"running": True})
        calls.append(request)
        if failure == "timeout":
            raise httpx.ReadTimeout("secret-input")
        if failure == "http":
            return httpx.Response(500, text="secret-input")
        if failure == "redirect":
            return httpx.Response(302, headers={"Location": "https://leak.test/secret-input"})
        if failure == "oversize":
            return httpx.Response(200, content=b"x" * (6 * 1024 * 1024))
        if failure == "bad-image":
            return httpx.Response(200, json={"screenshot": base64.b64encode(b"secret-input").decode()})
        return httpx.Response(200, text="secret-input")
    http(handler)
    screenshot = failure in {"bad-image", "oversize", "bad-json"}
    result = await (tools.peek("screenshot", __user__=USER) if screenshot else
                    tools.poke("keyboard.type", {"text": "secret-input"}, __user__=USER))
    assert result.startswith("Error:") and "secret-input" not in result
    assert len(calls) == 1


@pytest.mark.parametrize("access,wrapped", [("private", True), ("public", True), ("public", False)])
@pytest.mark.story("person-sees-the-desktop")
async def test_vnc_preview_uses_existing_policy_and_landing_path(tools, sandbox, http, access, wrapped):
    tools.valves.preview_wrapper_url = "https://wrapper.test/register" if wrapped else ""
    tools.valves.preview_wrapper_key = "wrapper-secret" if wrapped else ""
    calls = []
    def handler(request):
        calls.append(request)
        if request.url.path == "/sb/computeruse/status":
            assert request.method == "GET"
            return httpx.Response(200, json={"status": "active"})
        if request.url.path == "/sb/processes":
            assert "websockify" in argv_of(request)[2]
            return httpx.Response(201, json=process())
        if request.url.host == "api.test":
            assert (request.method, request.url.path) == ("POST", "/sandboxes/sb/ports/6080/signed-preview-urls")
            return httpx.Response(200, json={"url": "https://signed.test/?token=secret-token"})
        assert (request.method, request.url.host, request.url.path) == ("POST", "wrapper.test", "/register")
        registration = json.loads(request.content)
        assert registration["access"] == access and registration["owner"]["email"] == USER["email"]
        return httpx.Response(200, json={"url": "https://protected.test/", "expires_at": "2099-01-01T00:00:00Z"})
    http(handler)
    result = await tools.expose("vnc", access, __user__=USER, __event_call__=AsyncMock(return_value=True))
    assert "/vnc.html?" in result and "path=websockify" in result
    assert "logged-in accounts" in result
    assert ("secret-token" in result) is not wrapped
    assert len(calls) == (4 if wrapped else 3)


@pytest.mark.story("person-sees-the-desktop", "private-means-owner-only")
async def test_vnc_does_not_start_desktop_or_downgrade_private(tools, sandbox, http):
    calls = []
    def handler(request):
        calls.append(request)
        assert (request.method, request.url.path) == ("GET", "/sb/computeruse/status")
        return httpx.Response(200, json={"status": "inactive"})
    http(handler)
    result = await tools.expose("vnc", "private", __user__=USER)
    assert result.startswith("Error:") and "not active" in result
    assert len(calls) == 1
    calls.clear()
    bridge = process()
    http(lambda r: httpx.Response(200, json=bridge if r.method == "POST" else {"status": "active"}))
    result = await tools.expose("vnc", "private", __user__=USER)
    assert result.startswith("Error:") and "no private preview service" in result and "https://" not in result
    bridge = process("this sandbox image has no noVNC bridge", 1)
    result = await tools.expose("vnc", "public", __user__=USER, __event_call__=AsyncMock(return_value=True))
    assert result.startswith("Error:") and "no noVNC bridge" in result and "https://" not in result


@pytest.mark.parametrize("wrapper_url,key,cause", [
    ("", "", "no private preview service"),                       # nothing configured
    ("http://wrapper.test/register", "key", "misconfigured"),     # plaintext endpoint
    ("https://wrapper.test/register", "", "misconfigured"),       # half configured
])
@pytest.mark.story("private-means-owner-only", "small-agent-copes")
async def test_private_preview_failure_names_its_cause(tools, sandbox, http, wrapper_url, key, cause):
    # The playtest's model recovered only after a 2.4k-token manual read,
    # because both causes produced one generic message (#132).
    tools.valves.preview_wrapper_url, tools.valves.preview_wrapper_key = wrapper_url, key
    http(lambda request: httpx.Response(201, json=process("reachable")))
    result = await tools.expose("http:5000", "private", __user__=USER)
    assert result.startswith("Error:") and cause in result and "https://" not in result


def only_checked_listener(calls):
    """No URL was minted or registered: nothing beyond the in-sandbox check."""
    return [(r.url.host, r.url.path) for r in calls] == [("proxy.test", "/sb/processes")]


@pytest.fixture
def preview(tools, sandbox, http):
    upstream, protected, secret = "https://secret.preview.test/", "https://owner.preview.test/", "installation-secret"
    tools.valves.preview_wrapper_url = "https://wrapper.test/register"
    tools.valves.preview_wrapper_key = secret
    good = {"url": protected, "expires_at": "2099-01-01T00:00:00Z"}

    async def invoke(payload=None, status=200, target="http:5000", user=USER,
                     access="private", tag="", setup_failure=False, upstream_headers=None,
                     acknowledged=False, confirm=True):
        calls, events = [], []
        async def emit(event):
            events.append(event)
        def handler(request):
            calls.append(request)
            if request.url.host == "wrapper.test":
                assert (request.method, request.url.path) == ("POST", "/register")
                if payload == "timeout":
                    raise httpx.ReadTimeout(upstream + secret)
                if payload == "malformed":
                    return httpx.Response(200, text=upstream + secret)
                return httpx.Response(status, json=good if payload is None else payload)
            if request.url.path.endswith("/signed-preview-urls"):
                assert request.method == "POST" and request.url.host == "api.test"
                port = int(request.url.path.split("/")[-2])
                assert 1024 <= port <= 65535
                assert json.loads(request.content) == {"expires_in_seconds": 86400}
                return httpx.Response(200, json={"url": upstream})
            assert request.url.host == "proxy.test"
            assert (request.method, request.url.path) == ("POST", "/sb/processes")
            if setup_failure:
                return httpx.Response(200, json=process("checksum mismatch", 1))
            assert "PORT = " in argv_of(request)[2]
            return httpx.Response(201, json=process("reachable"))
        http(handler)
        result = await tools.expose(target, access, tag, upstream_headers=upstream_headers or {},
                                    public_headers_acknowledged=acknowledged,
                                    __user__=user, __event_emitter__=emit,
                                    __event_call__=AsyncMock(return_value=confirm))
        return result, calls, json.dumps(events)
    return SimpleNamespace(invoke=invoke, upstream=upstream, protected=protected, secret=secret, good=good,
                           tools=tools)


@pytest.mark.parametrize("access", ["public", "private"])
@pytest.mark.parametrize("state,message", [("loopback", "bound to 0.0.0.0"), ("absent", "nothing is listening on port 5000")])
@pytest.mark.story("dead-service-not-shared")
async def test_unreachable_service_never_mints_a_preview(tools, sandbox, http, access, state, message):
    tools.valves.preview_wrapper_url, tools.valves.preview_wrapper_key = "https://wrapper.test/register", "key"
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(201, json=process(state + "\n"))
    http(handler)
    confirm = AsyncMock(return_value=True)
    result = await tools.expose("http:5000", access, __user__=USER, __event_call__=confirm)
    assert result.startswith("Error:") and message in result and "https://" not in result
    confirm.assert_not_called()  # nobody is asked to publish a dead service
    assert calls == ["/sb/processes"]


@pytest.mark.parametrize("failure", [httpx.Response(503), httpx.Response(201, json=process("boom", 1))])
@pytest.mark.story("dead-service-not-shared")
async def test_broken_listener_check_does_not_block_exposure(tools, sandbox, http, failure):
    def handler(request):
        if request.url.host == "api.test":
            return httpx.Response(201, json={"url": "https://signed.test/"})
        return failure
    http(handler)
    result = await tools.expose("http:5000", "public", __user__=USER, __event_call__=AsyncMock(return_value=True))
    assert result.splitlines()[0] == "Service URL: https://signed.test/"


HEADER = "  sl  local_address rem_address   st\n"
@pytest.mark.parametrize("tcp,tcp6,expected", [
    ("0: 0100007F:1F40 00000000:0000 0A", None, "loopback"),
    ("0: 0200FF0A:1F40 00000000:0000 0A", None, "reachable"),
    ("0: 00000000:1F40 00000000:0000 0A", None, "reachable"),
    ("0: 0100007F:1F40 00000000:0000 0A\n1: 00000000:1F40 00000000:0000 0A", None, "reachable"),
    ("0: 00000000:1F41 00000000:0000 0A", None, "absent"),
    ("0: 00000000:1F40 00000000:0000 01", None, "absent"),  # established, not listening
    ("", "0: 00000000000000000000000000000000:1F40 0:0 0A", "reachable"),
    ("", "0: 00000000000000000000000001000000:1F40 0:0 0A", "loopback"),
    ("", "0: 0000000000000000FFFF00000100007F:1F40 0:0 0A", "loopback"),
    ("", "0: 0000000000000000FFFF00000200FF0A:1F40 0:0 0A", "reachable"),
])
@pytest.mark.story("dead-service-not-shared")
def test_listener_classification(tmp_path, tcp, tcp6, expected):
    (tmp_path / "tcp").write_text(HEADER + tcp + "\n" if tcp else HEADER)
    if tcp6 is not None:
        (tmp_path / "tcp6").write_text(HEADER + tcp6 + "\n")
    script = lathe._LISTENER_SCRIPT.replace("/proc/net", str(tmp_path))
    assert run_script("PORT = 8000\n" + script).strip() == expected


@pytest.mark.parametrize("target", ["http:1024", "http:5000", "http:65535"])
@pytest.mark.story("credentials-stay-server-side", "wrapper-plugs-in", "users-cannot-reach-each-other")
async def test_preview_uses_trusted_identity_and_hides_credentials(preview, target):
    result, calls, events = await preview.invoke(target=target)
    assert preview.protected in result and "Owner-authenticated" in result
    assert all(s not in result + events for s in [preview.upstream, preview.secret])
    registrations = [r for r in calls if r.url.host == "wrapper.test"]
    assert len(registrations) == 1
    assert json.loads(registrations[0].content) == {
        "owner": {"subject": USER["id"], "email": USER["email"]},
        "upstream_url": preview.upstream, "access": "private"}
    assert registrations[0].headers["Authorization"] == "Bearer " + preview.secret


@pytest.mark.parametrize("target", ["dufs", "ttyd", "code-server", "site:/absolute", "http:1023", "http:65536", "http:no"])
@pytest.mark.story("misuse-refused-with-the-fix", "public-is-explicit")
async def test_removed_or_invalid_expose_targets_fail_before_io(tools, monkeypatch, target):
    context = AsyncMock(side_effect=AssertionError("invalid target reached I/O"))
    monkeypatch.setattr(lathe, "_tool_context", context)
    assert (await tools.expose(target, "private", __user__=USER)).startswith("Error:")
    context.assert_not_called()


@pytest.mark.story("wrapper-plugs-in")
async def test_preview_tag_is_optional_untrusted_wrapper_hint(preview):
    result, calls, _ = await preview.invoke(tag="vscode")
    assert preview.protected in result
    request = next(r for r in calls if r.url.host == "wrapper.test")
    assert json.loads(request.content)["tag"] == "vscode"

    result, calls, _ = await preview.invoke(tag="official.example")
    assert result.startswith("Error: tag") and not calls


@pytest.mark.story("public-is-explicit")
async def test_public_preview_accepts_public_wrapper_result(preview):
    result, calls, events = await preview.invoke(access="public")
    assert preview.protected in result and "Public wrapped preview" in result
    assert all(s not in result + events for s in [preview.upstream, preview.secret])
    assert len([r for r in calls if r.url.host == "wrapper.test"]) == 1
    request = next(r for r in calls if r.url.host == "wrapper.test")
    assert json.loads(request.content)["access"] == "public"


@pytest.mark.parametrize("access", ["public", "private"])
@pytest.mark.parametrize("target", ["http:5000", "http:8000"])
@pytest.mark.story("upstream-headers-for-apps")
async def test_preview_headers_are_registration_scoped_and_not_echoed(preview, access, target):
    headers = {"Authorization": "Basic YXBwOnNlY3JldA==", "X-App-Mode": "demo"}
    result, calls, events = await preview.invoke(
        {**preview.good, "upstream_headers_applied": True}, access=access,
        target=target, upstream_headers=headers, acknowledged=access == "public")
    assert preview.protected in result
    assert all(value not in result + events for value in headers.values())
    registration = json.loads(next(r.content for r in calls if r.url.host == "wrapper.test"))
    assert registration["upstream_headers"] == headers
    assert registration["access"] == access
    assert registration["owner"] == {"subject": USER["id"], "email": USER["email"]}
    # A later headerless call must not inherit the previous exposure's values.
    _, calls, _ = await preview.invoke(access=access)
    assert "upstream_headers" not in json.loads(next(r.content for r in calls if r.url.host == "wrapper.test"))


@pytest.mark.parametrize("headers", [
    {"X" * 64: "x" * 4096, "X-Empty": ""},
    {f"X-{i}": "value" for i in range(16)},
    {"X-A": "x" * 4096, "X-B": "x" * 4090},
])
@pytest.mark.story("upstream-headers-for-apps")
async def test_upstream_header_bounds_are_inclusive(preview, headers):
    result, calls, _ = await preview.invoke(
        {**preview.good, "upstream_headers_applied": True}, access="public", upstream_headers=headers,
        acknowledged=True)
    assert preview.protected in result
    request = next(r for r in calls if r.url.host == "wrapper.test")
    assert json.loads(request.content)["upstream_headers"] == headers


@pytest.mark.parametrize("access", ["public", "private"])
@pytest.mark.parametrize("failure", ["missing", "false", "string", "integer", "timeout", "malformed", "refused"])
@pytest.mark.story("private-means-owner-only", "upstream-headers-for-apps")
async def test_header_requests_cannot_silently_downgrade(preview, access, failure):
    payload = dict(preview.good)
    if failure in ("false", "string", "integer"):
        payload["upstream_headers_applied"] = {"false": False, "string": "true", "integer": 1}[failure]
    elif failure in ("timeout", "malformed"):
        payload = failure
    elif failure == "refused":
        payload = {"error": "Bearer secret-app-credential"}
    result, calls, events = await preview.invoke(
        payload, 409 if failure == "refused" else 200, access=access, acknowledged=access == "public",
        upstream_headers={"Authorization": "Bearer secret-app-credential"})
    assert result.startswith("Error:")
    assert all(value not in result + events for value in (
        preview.upstream, preview.protected, preview.secret, "secret-app-credential"))
    assert len([r for r in calls if r.url.host == "wrapper.test"]) == 1


@pytest.mark.parametrize("access", ["public", "private"])
@pytest.mark.story("upstream-headers-for-apps")
async def test_header_requests_require_wrapper_before_signing(preview, tools, access):
    tools.valves.preview_wrapper_key = ""
    result, calls, events = await preview.invoke(
        access=access, acknowledged=access == "public",
        upstream_headers={"Authorization": "secret-app-credential"})
    assert result.startswith("Error:") and only_checked_listener(calls)
    assert "secret-app-credential" not in result + events


@pytest.mark.parametrize("headers", [{"Authorization": "Bearer credential-canary"}, {"X-Empty": ""}])
@pytest.mark.story("public-is-explicit", "upstream-headers-for-apps")
async def test_public_injection_requires_acknowledgement_before_io(module, monkeypatch, headers):
    context = AsyncMock(side_effect=AssertionError("unacknowledged public injection reached I/O"))
    monkeypatch.setattr(module, "_tool_context", context)
    for access in ("public", " PUBLIC "):
        result = await module.Tools().expose("http:5000", access, upstream_headers=headers)
        assert result.startswith("Error:") and "public_headers_acknowledged" in result
        assert "credential-canary" not in result
    context.assert_not_called()


@pytest.mark.parametrize("access,headers,acknowledged", [
    ("private", {"Authorization": "Bearer app"}, False),
    ("public", {}, False),
    ("public", {"Authorization": "Bearer app"}, True),
])
@pytest.mark.story("upstream-headers-for-apps")
async def test_acknowledgement_needed_only_for_public_injection(module, monkeypatch, access, headers, acknowledged):
    context = AsyncMock(return_value="accepted")
    monkeypatch.setattr(module, "_tool_context", context)
    result = await module.Tools().expose("http:5000", access, upstream_headers=headers,
                                         public_headers_acknowledged=acknowledged,
                                         __event_call__=AsyncMock(return_value=True))
    assert result == "accepted"
    context.assert_awaited_once()


@pytest.mark.parametrize("headers", [
    {"Host": "credential-canary"}, {"cOoKiE": "credential-canary"},
    {"Origin": "credential-canary"}, {"X-Forwarded-Owner": "credential-canary"},
    {"Connection": "credential-canary"}, {"Content-Length": "12"},
    {"Sec-WebSocket-Protocol": "credential-canary"}, {"X-Daytona-Token": "credential-canary"},
    {"Bad Name": "credential-canary"}, {"": "credential-canary"}, {"X" * 65: "value"},
    {"X-App": "credential-canary\r\nHost: attacker"}, {"X-App": "\x00"},
    {"X-App": "\t"}, {"X-App": "é"}, {"X-App": "\x7f"},
    {"X-App": "x" * 4097}, {f"X-{i}": "value" for i in range(17)},
    {"X-A": "x" * 4096, "X-B": "x" * 4096},
    {"Authorization": "credential-canary", "authorization": "other"},
])
@pytest.mark.story("upstream-headers-for-apps")
async def test_invalid_upstream_headers_rejected_before_io(module, monkeypatch, headers):
    context = AsyncMock(side_effect=AssertionError("invalid header input reached I/O"))
    monkeypatch.setattr(module, "_tool_context", context)
    result = await module.Tools().expose("http:5000", "public", upstream_headers=headers)
    assert result.startswith("Error: upstream_headers")
    assert "credential-canary" not in result
    context.assert_not_called()


@pytest.mark.story("public-consequence-told-to-person", "public-is-explicit")
async def test_public_preview_without_a_way_to_ask_is_refused_before_io(module, monkeypatch):
    context = AsyncMock(side_effect=AssertionError("unconfirmable public preview reached I/O"))
    monkeypatch.setattr(module, "_tool_context", context)
    for target in ("http:5000", "vnc"):
        result = await module.Tools().expose(target, "public")
        assert result.startswith("Error:") and "confirmation" in result and "Nothing was published" in result
    context.assert_not_called()


@pytest.mark.story("public-consequence-told-to-person", "public-is-explicit")
async def test_public_preview_asks_the_person_before_publishing(preview):
    # Declined: the listener was checked, but nothing was signed or registered.
    result, calls, events = await preview.invoke(access="public", confirm=False)
    assert "cancelled by the user" in result and "Nothing was published" in result
    assert only_checked_listener(calls) and preview.upstream not in result

    # The person, not only the agent, reads the consequence; header names but never values.
    asked = []
    async def confirm(event):
        asked.append(event)
        return True
    preview.good["upstream_headers_applied"] = True
    result = await preview.tools.expose("http:5000", "public", upstream_headers={"Authorization": "Bearer app-canary"},
                                        public_headers_acknowledged=True, __user__=USER, __event_call__=confirm)
    assert "Service URL:" in result and len(asked) == 1
    message = asked[0]["data"]["message"]
    assert asked[0]["type"] == "confirmation" and "Anyone who has the URL" in message
    assert "Authorization" in message and "app-canary" not in message

    # Private previews never ask.
    never = AsyncMock(side_effect=AssertionError("private preview asked for confirmation"))
    result = await preview.tools.expose("http:5000", "private", __user__=USER, __event_call__=never)
    assert "Service URL:" in result


@pytest.mark.parametrize("failure,status", [
    ("timeout", 200), ("malformed", 200),
    ({"expires_at": "2099-01-01T00:00:00Z"}, 200), ({"error": "refused"}, 409),
])
@pytest.mark.story("public-is-explicit")
async def test_public_preview_falls_back_to_direct_url(preview, failure, status):
    payload = failure
    result, calls, _ = await preview.invoke(payload, status, access="public")
    assert preview.upstream in result and "Public direct preview" in result
    assert preview.secret not in result
    assert len([r for r in calls if r.url.host == "wrapper.test"]) == 1


@pytest.mark.parametrize("failure", ["upstream", "missing-url", "http", "leak", "expired", "naive", "500", "302", "malformed", "timeout"])
@pytest.mark.story("credentials-stay-server-side", "private-means-owner-only")
async def test_preview_failures_are_closed_and_redacted(preview, failure):
    changes = {
        "upstream": {"url": preview.upstream}, "missing-url": {"url": None},
        "http": {"url": "http://insecure.test/"}, "leak": {"url": preview.protected + "?leak=" + preview.upstream},
        "expired": {"expires_at": "2000-01-01T00:00:00Z"}, "naive": {"expires_at": "2099-01-01T00:00:00"},
    }
    payload = {**preview.good, **changes[failure]} if failure in changes else failure
    status = int(failure) if failure.isdigit() else 200
    if status != 200:
        payload = {"error": preview.upstream + preview.secret}
    result, calls, events = await preview.invoke(payload, status)
    assert result.startswith("Error:")
    assert all(s not in result + events for s in [preview.protected, preview.upstream, preview.secret])
    assert len([r for r in calls if r.url.host == "wrapper.test"]) == 1


@pytest.mark.story("wrapper-or-direct-chosen")
async def test_preview_configuration_and_direct_mode(preview, tools):
    result, calls, _ = await preview.invoke(access="secret")
    assert result.startswith("Error:") and not calls
    result, calls, _ = await preview.invoke(user={"email": USER["email"]})
    assert result.startswith("Error:") and only_checked_listener(calls)
    tools.valves.preview_wrapper_key = ""
    result, calls, _ = await preview.invoke()
    assert result.startswith("Error:") and only_checked_listener(calls)
    tools.valves.preview_wrapper_url = ""
    result, calls, _ = await preview.invoke()
    assert result.startswith("Error:") and preview.upstream not in result
    result, calls, _ = await preview.invoke(access="public")
    assert preview.upstream in result and "bearer credential" in result
    assert not any(r.url.host == "wrapper.test" for r in calls)
    result, calls, _ = await preview.invoke(target="ssh")
    assert result.startswith("Error:") and not calls


@pytest.mark.parametrize("failure", [503, "transport", "json", "shape"])
@pytest.mark.story("uncertain-run-never-replayed")
async def test_interpret_ambiguous_response_never_replays(tools, sandbox, http, failure):
    calls = []
    def handler(request):
        calls.append(request)
        assert request.url.path == "/sb/processes"
        if failure == "transport":
            raise httpx.ReadError("lost response", request=request)
        if failure == 503:
            return httpx.Response(503)
        return httpx.Response(200, json=process("not json" if failure == "json" else "{}"))
    http(handler)
    result = await tools.interpret("x = 1", __user__=USER, __chat_id__="chat")
    assert "outcome may be unknown" in result and "Do not automatically replay" in result
    assert len(calls) == 1


@pytest.mark.parametrize("kwargs,chat,detail", [
    ({"code": " "}, "chat", "empty code"),
    ({"code": "x = 1", "timeout": -1}, "chat", "zero or positive"),
    ({"code": "x = 1"}, "", "conversation ID"),
    ({"code": "#" + "x" * 100000}, "chat", "command budget"),
])
@pytest.mark.story("misuse-refused-with-the-fix")
async def test_interpret_rejects_invalid_submissions_without_rpc(tools, sandbox, http, kwargs, chat, detail):
    http(lambda request: pytest.fail("invalid submission must not issue interpreter RPC"))
    result = await tools.interpret(**kwargs, __user__=USER, __chat_id__=chat)
    assert detail in result


if __name__ == "__main__":
    raise SystemExit(pytest.main(sys.argv[1:]))
