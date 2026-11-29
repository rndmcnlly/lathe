#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["httpx>=0.27"]
# ///
"""Reference retention job for Lathe sandboxes: report, and optionally delete, idle ones.

Lathe never deletes a sandbox on its own. Paused sandboxes keep their owners'
files indefinitely, so an administrator who wants a retention policy runs a job
like this one outside Open WebUI. It lists every Daytona sandbox carrying your
`deployment_label` key, reports owner, state, last activity and disk, and
selects those idle for longer than `--older-than-days`. It deletes nothing
unless you also pass `--delete`.

    DAYTONA_API_KEY=... uv run --script retention.py --label chat.example.com --older-than-days 90
    DAYTONA_API_KEY=... uv run --script retention.py --label chat.example.com --older-than-days 90 --delete

This is a reference to adapt, not a service. A weekly cron entry, with cron
mailing the output when the exit status is nonzero (`chronic` from moreutils
silences successful runs), might read:

    0 4 * * 1  cd /opt/lathe && chronic uv run --script retention.py --label chat.example.com --older-than-days 90 --delete

or, with systemd, a oneshot service on a weekly timer with `OnFailure=` pointing
at your alerting unit. Exit status: 0 when every selected deletion was proven,
1 when any deletion failed or could not be proven, 2 when the listing could not
be completed or the selection exceeded `--max-delete` (nothing was deleted).

It does not warn anyone. Lathe has no outbound channel to its users, and this
job has only an email address in a label. Warning owners before their data is
deleted is the administrator's responsibility, and it is an open gap: run the
dry run first, tell the people it lists (by mail, a banner in Open WebUI, a
course announcement), and give them time to export their work.

If your deployment sets `allow_sandbox_destroy=false` because another service
owns deletion, that service should normally own retention too: run this job
only if it is the one deleter, so that two policies never race. Either way, give
this job its own Daytona API key with `delete:sandboxes`, and keep that scope
off the key installed in Open WebUI.

Safety properties, each enforced below:
  - Only sandboxes whose labels contain the exact `--label` key are considered.
  - The owner label value must be a single plausible email, and no other
    sandbox may claim the same owner; otherwise the sandbox is skipped.
  - Search is an eventually consistent index, so every decision (labels,
    state, last activity) is made from the per-ID record, fetched again just
    before deletion. Deletion is proven only by a per-ID 404 or `deleted` state.
    A sandbox whose owner came back since the listing is spared, not deleted.
  - Only `paused` and `stopped` sandboxes are deleted. Transitional states,
    `running`, and failures needing a human are skipped and reported.
  - Listing is bounded by pages and wall-clock time and fails closed.
  - The API key is read from the environment and never printed.
"""

import argparse
import os
import re
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

DEFAULT_API_URL = "https://api.daytona.com"
PAGE_SIZE = 100
# Listing bounds fail CLOSED: exceeding either aborts before any deletion.
LIST_MAX_PAGES = 200
LIST_DEADLINE_SECONDS = 120.0
DELETE_DEADLINE_SECONDS = 60.0
POLL_INTERVAL_SECONDS = 2.0
DEFAULT_MAX_DELETE = 25

# Settled states a forgotten sandbox rests in. Everything else is either moving
# (queued, booting, pausing, stopping, deleting, ...), in use (running), or
# broken in a way a human should look at (failed, lost), so it is skipped.
DELETABLE_STATES = frozenset({"paused", "stopped"})
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+$")


class ListingIncomplete(RuntimeError):
    """The listing could not be completed, so absence of anything is unproven."""


@dataclass
class Row:
    """One sandbox as this job sees it, and what it decided to do with it."""
    id: str
    owner: str
    status: str
    last_activity: datetime | None
    disk_gib: float | None
    action: str = "keep"  # "keep", "delete", or "skip"
    reason: str = ""

    def idle_days(self, now: datetime) -> float | None:
        if self.last_activity is None:
            return None
        return (now - self.last_activity).total_seconds() / 86400


# ── Daytona HTTP ────────────────────────────────────────────────────────────


def list_labelled_ids(client: httpx.Client, label: str, *, clock=time.monotonic,
                      max_pages: int = LIST_MAX_PAGES, deadline: float = LIST_DEADLINE_SECONDS) -> list[str]:
    """IDs of search results carrying the exact label KEY, following every page.

    Search can only filter by key and value together, and we do not know the
    owners in advance, so we page through everything and filter here. Search
    results only nominate candidates; nothing is decided from them.
    """
    ids, seen_cursors, cursor, pages = {}, set(), None, 0
    stop = clock() + deadline
    while True:
        if pages >= max_pages:
            raise ListingIncomplete(f"sandbox search exceeded {max_pages} pages")
        if clock() >= stop:
            raise ListingIncomplete(f"sandbox search exceeded {deadline:g}s")
        pages += 1
        params = {"limit": PAGE_SIZE, **({"cursor": cursor} if cursor else {})}
        response = client.get("/sandboxes/search", params=params)
        response.raise_for_status()
        payload = response.json()
        for match in payload["sandboxes"]:
            if label in (match.get("labels") or {}) and match.get("status") != "deleted":
                ids[match["id"]] = None  # A dict keeps first-seen order and drops repeats.
        cursor = payload.get("next_cursor")
        if not cursor:
            return list(ids)
        if cursor in seen_cursors:
            raise ListingIncomplete("sandbox search repeated a pagination cursor")
        seen_cursors.add(cursor)


def get_record(client: httpx.Client, sandbox_id: str) -> dict | None:
    """The authoritative per-ID record, or None once the sandbox is deleted."""
    response = client.get(f"/sandboxes/{sandbox_id}")
    if response.status_code == 404:
        return None
    response.raise_for_status()
    record = response.json()
    return None if record.get("status") == "deleted" else record


# ── Deciding ────────────────────────────────────────────────────────────────


def parse_time(value) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def to_row(record: dict, label: str) -> Row:
    disk = record.get("disk_max_mib")
    disk_gib = disk / 1024 if isinstance(disk, (int, float)) else record.get("disk")
    return Row(
        id=record["id"],
        owner=(record.get("labels") or {}).get(label),
        status=str(record.get("status") or "unknown"),
        last_activity=parse_time(record.get("last_activity_at")),
        disk_gib=disk_gib if isinstance(disk_gib, (int, float)) else None,
    )


def decide(rows: list[Row], older_than: timedelta, now: datetime) -> list[Row]:
    """Mark each row keep, delete or skip. Skips are reported, never deleted."""
    owners = {}
    for row in rows:
        if isinstance(row.owner, str):
            owners[row.owner] = owners.get(row.owner, 0) + 1
    for row in rows:
        if not isinstance(row.owner, str) or not _EMAIL.match(row.owner):
            row.action, row.reason = "skip", "owner label is not a single email"
        elif owners[row.owner] > 1:
            row.action, row.reason = "skip", "owner has several sandboxes: reconcile by hand"
        elif row.last_activity is None:
            row.action, row.reason = "skip", "no readable last_activity_at"
        elif row.last_activity > now:
            row.action, row.reason = "skip", "last_activity_at is in the future"
        elif now - row.last_activity <= older_than:
            row.action, row.reason = "keep", "recently active"
        elif row.status not in DELETABLE_STATES:
            row.action, row.reason = "skip", f"state {row.status} is not paused or stopped"
        else:
            row.action, row.reason = "delete", f"idle more than {older_than.days} days"
    return sorted(rows, key=lambda r: (r.last_activity is not None, r.last_activity or now))


# ── Deleting ────────────────────────────────────────────────────────────────


def delete_and_prove(client: httpx.Client, row: Row, label: str, older_than: timedelta, now: datetime, *,
                     clock=time.monotonic, sleep=time.sleep,
                     deadline: float = DELETE_DEADLINE_SECONDS) -> tuple[str, str]:
    """Delete one sandbox and prove it gone.

    Returns ("deleted", detail), ("spared", why) when the owner came back since
    the listing, or ("failed", why) for anything an administrator must look at.
    """
    # Re-read right before acting: the owner may have resumed it since the listing.
    current = get_record(client, row.id)
    if current is None:
        return "deleted", "already gone before DELETE"
    fresh = to_row(current, label)
    if fresh.owner != row.owner:
        return "failed", "owner label changed since listing; not deleted"
    if fresh.status not in DELETABLE_STATES:
        return "spared", f"state became {fresh.status} since listing; not deleted"
    if fresh.last_activity is None or now - fresh.last_activity <= older_than:
        return "spared", "activity changed since listing; not deleted"

    response = client.delete(f"/sandboxes/{row.id}")
    if response.status_code != 404 and response.is_error:
        return "failed", f"DELETE returned HTTP {response.status_code}"

    # Only the per-ID record is authoritative; search may list it for a while yet.
    stop = clock() + deadline
    while True:
        if get_record(client, row.id) is None:
            return "deleted", "proven by its per-ID record"
        if clock() >= stop:
            return "failed", f"still present {deadline:g}s after DELETE: deletion unproven"
        sleep(POLL_INTERVAL_SECONDS)


# ── Reporting and CLI ───────────────────────────────────────────────────────


def format_row(row: Row, now: datetime) -> str:
    seen = row.last_activity.strftime("%Y-%m-%d %H:%M") if row.last_activity else "unknown"
    idle = row.idle_days(now)
    idle_text = f"{idle:.0f}d" if idle is not None else "?"
    disk = f"{row.disk_gib:g} GiB" if row.disk_gib is not None else "?"
    verdict = row.action + (f" ({row.reason})" if row.reason else "")
    return f"{row.id:<38} {str(row.owner):<32} {row.status:<10} {seen:<17} {idle_text:>6} {disk:>8}  {verdict}"


def parse_args(argv):
    parser = argparse.ArgumentParser(description="Report, and with --delete remove, idle Lathe sandboxes.")
    parser.add_argument("--label", required=True,
                        help="the deployment_label key set in Lathe's valves (e.g. chat.example.com)")
    parser.add_argument("--older-than-days", type=int, required=True,
                        help="select sandboxes whose last activity is older than this many days")
    parser.add_argument("--delete", action="store_true",
                        help="actually delete the selected sandboxes (default: dry run)")
    parser.add_argument("--max-delete", type=int, default=DEFAULT_MAX_DELETE,
                        help=f"refuse to delete anything if more than this many are selected (default {DEFAULT_MAX_DELETE})")
    args = parser.parse_args(argv)
    if args.older_than_days < 1:
        parser.error("--older-than-days must be at least 1")
    if not args.label.strip():
        parser.error("--label must not be empty")
    return args


def main(argv=None, *, transport=None, now=None, clock=time.monotonic, sleep=time.sleep, out=print) -> int:
    args = parse_args(argv)
    key = os.environ.get("DAYTONA_API_KEY", "")
    if not key:
        out("DAYTONA_API_KEY is not set.")
        return 2
    api_url = os.environ.get("DAYTONA_API_URL", DEFAULT_API_URL).rstrip("/")
    now = now or datetime.now(timezone.utc)
    older_than = timedelta(days=args.older_than_days)

    def say(text: str):
        out(text.replace(key, "[redacted]"))  # Belt and braces: nothing we print should hold it.

    headers = {"Authorization": f"Bearer {key}"}
    with httpx.Client(base_url=api_url, headers=headers, timeout=30.0, transport=transport) as client:
        try:
            ids = list_labelled_ids(client, args.label, clock=clock)
            records = [r for r in (get_record(client, i) for i in ids) if r is not None]
        except (ListingIncomplete, httpx.HTTPError, KeyError, ValueError) as exc:
            say(f"Listing failed, nothing deleted: {type(exc).__name__}: {exc}")
            return 2
        # The per-ID record must still carry the label key; search may be stale.
        rows = decide([to_row(r, args.label) for r in records if args.label in (r.get("labels") or {})],
                      older_than, now)
        selected = [r for r in rows if r.action == "delete"]

        say(f"{len(rows)} sandbox(es) labelled {args.label!r} at {api_url}, oldest activity first:")
        say(f"{'id':<38} {'owner':<32} {'state':<10} {'last activity':<17} {'idle':>6} {'disk':>8}  action")
        for row in rows:
            say(format_row(row, now))
        skipped = [r for r in rows if r.action == "skip"]
        say(f"Selected {len(selected)} older than {args.older_than_days} days; skipped {len(skipped)}.")

        if not args.delete:
            say("Dry run: nothing deleted. Pass --delete to delete the selected sandboxes.")
            return 0
        if len(selected) > args.max_delete:
            say(f"Refusing: {len(selected)} selected exceeds --max-delete {args.max_delete}. Nothing deleted.")
            return 2

        outcomes = {"deleted": [], "spared": [], "failed": []}
        for row in selected:
            try:
                outcome, detail = delete_and_prove(client, row, args.label, older_than, now, clock=clock, sleep=sleep)
            except httpx.HTTPError as exc:
                outcome, detail = "failed", f"{type(exc).__name__}: {exc}"
            outcomes[outcome].append((row, detail))
            say(f"{outcome.upper():<8}{row.id} ({row.owner}): {detail}")

    failed = outcomes["failed"]
    say(f"Deleted {len(outcomes['deleted'])} of {len(selected)}; spared {len(outcomes['spared'])} "
        f"that became active; {len(failed)} failed or unproven.")
    for row, detail in failed:
        say(f"  FAILED {row.id} ({row.owner}): {detail}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
