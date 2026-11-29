"""Offline tests for retention.py, the reference retention job.

A small in-memory Daytona serves search pages and per-ID records through
httpx.MockTransport. Its search index lags on purpose: deleted sandboxes stay
listed, as Daytona's eventually consistent index does, so only per-ID records
can prove a deletion.
"""

import importlib.util
import itertools
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import pytest

_spec = importlib.util.spec_from_file_location("retention", Path(__file__).with_name("retention.py"))
retention = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(retention)

LABEL = "chat.example.com"
KEY = "dtn_secret_key_for_tests"
NOW = datetime(2026, 11, 28, 12, 0, tzinfo=timezone.utc)


def sandbox(sid, owner="ada@example.com", *, days_idle=200, status="paused", labels=None, disk_max_mib=20480):
    return {
        "id": sid,
        "labels": labels if labels is not None else {LABEL: owner},
        "status": status,
        "last_activity_at": (NOW - timedelta(days=days_idle)).isoformat().replace("+00:00", "Z"),
        "disk_max_mib": disk_max_mib,
    }


class Daytona:
    """In-memory Daytona: lagging search, authoritative per-ID records.

    `after_delete[id]` picks what the per-ID record does after DELETE:
    "vanish" (404, the default), "status" (record says deleted), "linger"
    (still paused), or "refuse" (DELETE itself fails). Requests the fake does
    not expect are recorded and fail the test at teardown, even if the script
    under test swallows the resulting error.
    """

    def __init__(self, records, *, page_size=2, after_delete=None, search=None):
        self.records = {r["id"]: dict(r) for r in records}
        self.index = [dict(r) for r in records]  # Search never forgets.
        self.page_size, self.after_delete, self.search = page_size, after_delete or {}, search
        self.requests, self.unexpected = [], []
        self.after_response = lambda request: None  # Lets a test change the world mid-run.

    @property
    def deletes(self):
        return [path.rsplit("/", 1)[1] for method, path in self.requests if method == "DELETE"]

    def __call__(self, request: httpx.Request) -> httpx.Response:
        response = self.respond(request)
        self.after_response(request)
        return response

    def respond(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path))
        if request.headers.get("authorization") != f"Bearer {KEY}":
            self.unexpected.append(("unauthenticated", request.url.path))
            return httpx.Response(401)
        if request.method == "GET" and request.url.path == "/sandboxes/search":
            if self.search:
                return self.search(request)
            start = int(request.url.params.get("cursor", "0"))
            end = start + self.page_size
            return httpx.Response(200, json={"sandboxes": self.index[start:end],
                                             "next_cursor": str(end) if end < len(self.index) else None})
        sid = request.url.path.removeprefix("/sandboxes/")
        if request.method == "GET" and "/" not in sid:
            record = self.records.get(sid)
            return httpx.Response(200, json=record) if record else httpx.Response(404)
        if request.method == "DELETE" and sid in self.records:
            mode = self.after_delete.get(sid, "vanish")
            if mode == "refuse":
                return httpx.Response(500, json={"message": "internal error"})
            if mode == "vanish":
                del self.records[sid]
            elif mode == "status":
                self.records[sid]["status"] = "deleted"
            return httpx.Response(200)
        self.unexpected.append((request.method, request.url.path))
        return httpx.Response(500)


@pytest.fixture(autouse=True)
def no_real_http(monkeypatch):
    def refuse(*args, **kwargs):
        raise AssertionError("retention tests must never reach a real network")
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", refuse)
    monkeypatch.setenv("DAYTONA_API_KEY", KEY)
    monkeypatch.setenv("DAYTONA_API_URL", "https://daytona.invalid")


@pytest.fixture
def run():
    """Run the real CLI against a fake Daytona with a clock that advances only when slept."""
    fakes = []

    def go(daytona, *argv, clock=None):
        fakes.append(daytona)
        lines, elapsed = [], [0.0]

        def sleep(seconds):
            elapsed[0] += seconds
        code = retention.main(list(argv), transport=httpx.MockTransport(daytona), now=NOW,
                              clock=clock or (lambda: elapsed[0]), sleep=sleep, out=lines.append)
        return code, "\n".join(lines)

    yield go
    for daytona in fakes:
        assert not daytona.unexpected, f"unexpected Daytona requests: {daytona.unexpected}"


def args(*extra, days=90):
    return ("--label", LABEL, "--older-than-days", str(days), *extra)


@pytest.mark.story("retention-is-the-admins-job")
def test_dry_run_reports_oldest_first_and_deletes_nothing(run):
    daytona = Daytona([sandbox("newer", "bo@example.com", days_idle=120),
                       sandbox("oldest", "ada@example.com", days_idle=400, disk_max_mib=10240),
                       sandbox("fresh", "cy@example.com", days_idle=3)])
    code, output = run(daytona, *args())
    assert code == 0
    assert not daytona.deletes
    assert output.index("oldest") < output.index("newer") < output.index("fresh")
    assert "10 GiB" in output and "400d" in output and "ada@example.com" in output
    assert "Selected 2" in output and "Dry run: nothing deleted" in output


@pytest.mark.story("retention-is-the-admins-job")
def test_threshold_is_required_and_selects_only_older_sandboxes(run):
    with pytest.raises(SystemExit):
        retention.parse_args(["--label", LABEL])
    daytona = Daytona([sandbox("old", "ada@example.com", days_idle=91),
                       sandbox("boundary", "bo@example.com", days_idle=90),
                       sandbox("recent", "cy@example.com", days_idle=10)])
    code, _ = run(daytona, *args("--delete"))
    assert code == 0
    assert daytona.deletes == ["old"]


@pytest.mark.story("retention-is-the-admins-job", "never-touch-what-it-does-not-own")
def test_only_exact_label_and_unambiguous_owner_are_deleted(run):
    daytona = Daytona([
        sandbox("ours", "ada@example.com"),
        sandbox("other-deployment", labels={"chat.other.org": "ada@example.com"}),
        sandbox("prefix-lookalike", labels={LABEL + ".staging": "bo@example.com"}),
        sandbox("unlabelled", labels={}),
        sandbox("empty-owner", labels={LABEL: ""}),
        sandbox("not-an-email", labels={LABEL: "shared-lab-machine"}),
        sandbox("twin-1", "dup@example.com"),
        sandbox("twin-2", "dup@example.com"),
    ])
    # Search still says it is ours, but the authoritative record lost the label.
    daytona.index.append(sandbox("relabelled", "eve@example.com"))
    daytona.records["relabelled"] = sandbox("relabelled", labels={"someone.else": "eve@example.com"})
    code, output = run(daytona, *args("--delete"))
    assert code == 0
    assert daytona.deletes == ["ours"]
    for skipped in ("empty-owner", "not-an-email", "twin-1", "twin-2"):
        assert skipped in output  # Reported, so an administrator can reconcile them.
    for foreign in ("other-deployment", "prefix-lookalike", "unlabelled", "relabelled"):
        assert foreign not in output


@pytest.mark.story("retention-is-the-admins-job")
@pytest.mark.parametrize("status", ["running", "pausing", "stopping", "booting", "deleting", "failed", "lost"])
def test_unsettled_states_are_skipped_and_reported(run, status):
    daytona = Daytona([sandbox("moving", status=status), sandbox("settled", "bo@example.com", status="stopped")])
    code, output = run(daytona, *args("--delete"))
    assert code == 0
    assert daytona.deletes == ["settled"]
    assert f"state {status} is not paused or stopped" in output


@pytest.mark.story("retention-is-the-admins-job")
def test_pagination_is_followed_to_the_last_page(run):
    daytona = Daytona([sandbox(f"noise-{n}", labels={"other": "x"}) for n in range(5)]
                      + [sandbox("straggler", "ada@example.com")], page_size=2)
    code, _ = run(daytona, *args("--delete"))
    assert code == 0
    assert daytona.deletes == ["straggler"]
    assert sum(path == "/sandboxes/search" for _, path in daytona.requests) == 3


def endless(request):
    n = int(request.url.params.get("cursor", "0"))
    return httpx.Response(200, json={"sandboxes": [sandbox(f"old-{n}", f"u{n}@example.com")],
                                     "next_cursor": str(n + 1)})


def repeating(request):
    return httpx.Response(200, json={"sandboxes": [sandbox("old", "ada@example.com")], "next_cursor": "same"})


@pytest.mark.story("retention-is-the-admins-job")
@pytest.mark.parametrize("search, seconds_per_tick, reason", [
    (endless, 0.1, "exceeded 200 pages"),
    (repeating, 0.1, "repeated a pagination cursor"),
    (endless, 50, "exceeded 120s"),
], ids=["distinct-cursors-forever", "repeated-cursor", "wall-clock"])
def test_unbounded_pagination_fails_closed_before_any_deletion(run, search, seconds_per_tick, reason):
    # The clock always creeps forward, so a missing guard still ends on the other one: fail, not hang.
    ticks = itertools.count()
    daytona = Daytona([], search=search)
    code, output = run(daytona, *args("--delete"), clock=lambda: next(ticks) * seconds_per_tick)
    assert code == 2
    assert reason in output and "nothing deleted" in output
    assert {path for _, path in daytona.requests} == {"/sandboxes/search"}


@pytest.mark.story("retention-is-the-admins-job")
@pytest.mark.parametrize("after_delete, proven", [
    ("vanish", True),   # Per-ID 404.
    ("status", True),   # Per-ID record says deleted.
    ("linger", False),  # Search may look plausible, but the record is still there.
])
def test_deletion_is_proven_only_by_the_per_id_record(run, after_delete, proven):
    daytona = Daytona([sandbox("old")], after_delete={"old": after_delete})
    # Make search agree that the sandbox is gone, so only the per-ID record can tell.
    daytona.search = lambda request: httpx.Response(200, json={"sandboxes": [] if daytona.deletes
                                                               else daytona.index, "next_cursor": None})
    code, output = run(daytona, *args("--delete"))
    assert daytona.deletes == ["old"]
    assert (code == 0) is proven
    if not proven:
        assert "deletion unproven" in output and "1 failed or unproven" in output


@pytest.mark.story("retention-is-the-admins-job")
def test_one_failed_deletion_does_not_stop_the_rest_but_fails_the_run(run):
    daytona = Daytona([sandbox("a", "a@example.com", days_idle=300),
                       sandbox("b", "b@example.com", days_idle=200),
                       sandbox("c", "c@example.com", days_idle=100)],
                      after_delete={"b": "refuse"})
    code, output = run(daytona, *args("--delete"))
    assert code == 1
    assert daytona.deletes == ["a", "b", "c"]
    assert "a" not in daytona.records and "c" not in daytona.records and "b" in daytona.records
    summary = output[output.index("Deleted 2 of 3"):]
    assert "FAILED b (b@example.com): DELETE returned HTTP 500" in summary


@pytest.mark.story("retention-is-the-admins-job")
def test_owner_returning_after_the_listing_is_spared(run):
    daytona = Daytona([sandbox("old")])

    def owner_resumes(request):
        if request.url.path == "/sandboxes/old":  # Right after the listing reads the record.
            daytona.records["old"] = sandbox("old", status="running", days_idle=0)
    daytona.after_response = owner_resumes
    code, output = run(daytona, *args("--delete"))
    assert code == 0
    assert not daytona.deletes
    assert "SPARED" in output and "state became running" in output


@pytest.mark.story("retention-is-the-admins-job")
def test_too_many_selected_refuses_to_delete_anything(run):
    daytona = Daytona([sandbox(f"s{n}", f"u{n}@example.com") for n in range(4)])
    code, output = run(daytona, *args("--delete", "--max-delete", "3"))
    assert code == 2
    assert not daytona.deletes
    assert "exceeds --max-delete 3" in output


@pytest.mark.story("retention-is-the-admins-job")
def test_api_key_is_sent_but_never_printed(run):
    def echoes_key(request):
        # A misbehaving upstream that reflects the credential back in its error.
        return httpx.Response(500, text=f"bad token {request.headers['authorization']}")
    daytona = Daytona([sandbox("old")], after_delete={"old": "refuse"})
    code, output = run(daytona, *args("--delete"))
    assert code == 1 and KEY not in output
    failing = Daytona([], search=echoes_key)
    code, output = run(failing, *args("--delete"))
    assert code == 2 and KEY not in output
    assert all(method == "GET" for method, _ in failing.requests)  # Authenticated, per the fake.
