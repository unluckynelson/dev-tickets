"""Ticket changes posted to Slack channels and Discord webhooks.

A `ChatDestination` is a channel and the topics it wants (`TOPICS`). Every recorded
event (`service._record`) is matched against them in its own transaction and left
in an outbox (`ChatDelivery`), so a change that rolls back posts nothing and a slow
or failing chat service never slows or fails a save. After the commit a background
thread posts what is due; `devtickets_notify` (cron, every minute) posts whatever
that missed and retries failures. Posting never happens on a client install: the
hub records the events.

What is due is grouped by destination and ticket, so a save that moved a ticket
and reassigned it is one message with two lines. On Slack a ticket's first post
starts a thread and its later changes reply in it (a close also shows in the
channel); Discord webhooks cannot reply in threads, so each is a message of its own.

A channel reaches people the board's `CAN_ACCESS` never asked about, so a post says
*what* changed and links to the board; the ticket's own text (its description, a
comment) is added only for a destination with `include_text`. Attachments are never
posted. What people typed is escaped for each service, so a title cannot say
`<!channel>` or `@everyone` to anybody.

Every request goes through `transport`, one function over urllib, so tests answer
for Slack and Discord.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from dataclasses import dataclass
from datetime import timedelta

from django.db import close_old_connections, connections, transaction
from django.db.models import Q
from django.utils import timezone

from . import conf, digest, mentions, notify, states
from .models import ChatDelivery, ChatDestination, ChatThread, DevTicket, TicketEvent

log = logging.getLogger(__name__)

Kind = TicketEvent.Kind

# What a destination can post, in the order Settings lists them. Edits to a title,
# description, labels, links or files are left to the bell: too much for a channel.
TOPICS = (
    ("created", "New tickets"),
    ("moved", "Moved to another lane"),
    ("closed", "Closed (done, canceled, duplicate)"),
    ("assigned", "Assigned"),
    ("priority", "Priority changed"),
    ("comment", "Comments"),
)
TOPIC_KEYS = tuple(k for k, _ in TOPICS)
DEFAULT_TOPICS = ["created", "closed", "comment"]

# A failed post is tried again after each of these, then given up.
BACKOFF = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=30), timedelta(hours=2))
# Not news any more: dropped unposted, so a channel fixed after a week is not flooded.
STALE_AFTER = timedelta(days=2)
# How long a sender holds a destination; longer than any one run takes.
LEASE = timedelta(minutes=2)
EXCERPT = 300

SLACK_API = "https://slack.com/api/"
DISCORD_URL = re.compile(
    r"^https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/(?:v\d+/)?webhooks/(\d+)/([\w-]+)$"
)
# Discord embed colours, by the type of the lane a ticket is in.
COLOURS = {
    "triage": 0x8B5CF6, "backlog": 0x94A3B8, "unstarted": 0x64748B, "started": 0xF59E0B,
    "completed": 0x22C55E, "canceled": 0x9CA3AF, "duplicate": 0x9CA3AF,
}  # fmt: skip


class ChatError(Exception):
    """A post or lookup that failed, worded for the person in Settings.
    `retry_after`: seconds the service asked us to wait (429)."""

    def __init__(self, message: str, retry_after: float | None = None):
        super().__init__(message)
        self.retry_after = retry_after


# --- HTTP -------------------------------------------------------------------------


def transport(
    method: str, url: str, body: bytes | None, headers: dict, timeout: float
) -> tuple[int, dict, bytes]:
    """One request: (status, headers with lower-case names, body). Raises OSError
    when the service cannot be reached."""
    request = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return (
                response.status,
                {k.lower(): v for k, v in response.headers.items()},
                response.read(),
            )
    except urllib.error.HTTPError as exc:
        return exc.code, {k.lower(): v for k, v in (exc.headers or {}).items()}, exc.read()


def _timeout() -> float:
    return float(conf.get("CHAT_TIMEOUT"))


def _retry_after(status: int, headers: dict, data) -> float | None:
    if status != 429:
        return None
    seconds = headers.get("retry-after")
    if seconds is None and isinstance(data, dict):
        seconds = data.get("retry_after")
    try:
        return max(1.0, float(seconds))
    except (TypeError, ValueError):
        return 60.0


def _json(raw: bytes):
    try:
        return json.loads(raw or b"null")
    except ValueError:
        return None


# --- Slack ------------------------------------------------------------------------

SLACK_HELP = {
    "invalid_auth": "Slack does not accept that token.",
    "not_authed": "Slack does not accept that token.",
    "token_revoked": "That Slack token has been revoked.",
    "account_inactive": "That Slack token's app or user is no longer active.",
    "missing_scope": "The Slack app is missing a scope it needs (see the README).",
    "channel_not_found": "Slack cannot find that channel; it may have been deleted.",
    "not_in_channel": "The bot is not in that channel: /invite it there first.",
    "is_archived": "That Slack channel is archived.",
}


def slack_token() -> str:
    return str(conf.get("SLACK_TOKEN") or "").strip()


def slack_call(
    method: str, token: str, payload: dict | None = None, *, get: bool = False,
    timeout: float | None = None,
) -> dict:  # fmt: skip
    """A Slack Web API method's answer, or ChatError with Slack's reason."""
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    url = SLACK_API + method
    body = None
    if get:
        if payload:
            url += "?" + urllib.parse.urlencode(payload)
    else:
        headers["Content-Type"] = "application/json; charset=utf-8"
        body = json.dumps(payload or {}).encode()
    try:
        status, answer_headers, raw = transport(
            "GET" if get else "POST", url, body, headers,
            _timeout() if timeout is None else timeout,
        )  # fmt: skip
    except (OSError, ValueError) as exc:
        raise ChatError(f"Could not reach Slack: {exc}") from exc
    data = _json(raw)
    wait = _retry_after(status, answer_headers, data)
    if wait is not None:
        raise ChatError("Slack asked us to slow down.", retry_after=wait)
    if not isinstance(data, dict):
        raise ChatError(f"Slack answered {status} with something that is not JSON.")
    if not data.get("ok"):
        error = str(data.get("error") or f"HTTP {status}")
        raise ChatError(SLACK_HELP.get(error, f"Slack said: {error}"))
    return data


def slack_whoami(token: str) -> dict:
    """`auth.test`: the workspace and bot a token speaks for."""
    data = slack_call("auth.test", token)
    return {"workspace": str(data.get("team") or ""), "bot": str(data.get("user") or "")}


@dataclass(frozen=True)
class Channel:
    id: str
    name: str
    private: bool
    member: bool


_CHANNELS_TTL = 300.0
_channels: dict[str, tuple[float, list[Channel]]] = {}


def slack_channels(token: str, *, fresh: bool = False) -> list[Channel]:
    """Every channel the token can see, by name; kept for five minutes, since a
    workspace's list takes a request per 200 channels."""
    cache_key = hashlib.sha256(token.encode()).hexdigest()
    cached = _channels.get(cache_key)
    if cached and not fresh and time.monotonic() - cached[0] < _CHANNELS_TTL:
        return cached[1]
    found: list[Channel] = []
    cursor = ""
    for _page in range(50):
        params = {
            "types": "public_channel,private_channel", "exclude_archived": "true",
            "limit": "200",
        }  # fmt: skip
        if cursor:
            params["cursor"] = cursor
        data = slack_call("conversations.list", token, params, get=True)
        for c in data.get("channels") or []:
            found.append(Channel(
                id=str(c.get("id")), name=str(c.get("name") or ""),
                private=bool(c.get("is_private")), member=bool(c.get("is_member")),
            ))  # fmt: skip
        cursor = str((data.get("response_metadata") or {}).get("next_cursor") or "")
        if not cursor:
            break
    found.sort(key=lambda c: c.name)
    _channels[cache_key] = (time.monotonic(), found)
    return found


def slack_escape(text: str) -> str:
    """Slack's three control characters, so typed text cannot link or ping anyone."""
    return str(text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# --- Discord ----------------------------------------------------------------------


def discord_url_ok(url: str) -> bool:
    """Only Discord's own webhook addresses: anything else would let Settings make
    the server request a URL of someone's choosing."""
    return bool(DISCORD_URL.match((url or "").strip()))


def discord_hint(url: str) -> str:
    """Enough of a webhook URL to recognise it by; its token stays hidden."""
    found = DISCORD_URL.match(url or "")
    return f"…/webhooks/{found[1]}/…{found[2][-4:]}" if found else ""


_DISCORD_MARKUP = re.compile(r"([\\*_~`|>\[\]()#-])")


def discord_escape(text: str) -> str:
    return _DISCORD_MARKUP.sub(r"\\\1", str(text or ""))


def discord_call(url: str, payload: dict | None = None, *, get: bool = False) -> dict:
    if not discord_url_ok(url):
        raise ChatError("That is not a Discord webhook URL.")
    headers = {"Accept": "application/json", "User-Agent": "dev-tickets"}
    body = None
    target = url
    if not get:
        headers["Content-Type"] = "application/json"
        body = json.dumps(payload or {}).encode()
        target = f"{url}?wait=true"
    try:
        status, answer_headers, raw = transport(
            "GET" if get else "POST", target, body, headers, _timeout()
        )
    except (OSError, ValueError) as exc:
        raise ChatError(f"Could not reach Discord: {exc}") from exc
    data = _json(raw)
    wait = _retry_after(status, answer_headers, data)
    if wait is not None:
        raise ChatError("Discord asked us to slow down.", retry_after=wait)
    if status in (401, 404):
        raise ChatError("Discord does not know that webhook; it may have been deleted.")
    if status >= 300:
        message = data.get("message") if isinstance(data, dict) else ""
        raise ChatError(f"Discord answered {status}" + (f": {message}" if message else "."))
    return data if isinstance(data, dict) else {}


def discord_whoami(url: str) -> dict:
    """The webhook's own name, which Discord shows as the poster."""
    data = discord_call(url, get=True)
    return {"name": str(data.get("name") or "")}


# --- what goes out ----------------------------------------------------------------


def topics_of(event: TicketEvent, ticket: DevTicket) -> list[str]:
    """The topics an event belongs to; a move into a closed lane is both."""
    if event.kind == Kind.CREATED:
        return ["created"]
    if event.kind == Kind.STATE:
        return ["moved", "closed"] if ticket.state in states.closed_keys() else ["moved"]
    if event.kind == Kind.ASSIGNEE:
        return ["assigned"]
    if event.kind == Kind.PRIORITY:
        return ["priority"]
    if event.kind == Kind.COMMENT:
        return ["comment"]
    return []


def _wants(dest: ChatDestination, topics: list[str], lane: str) -> str | None:
    """The topic `dest` posts this event under, or None."""
    wanted = set(dest.events or [])
    if "closed" in topics and "closed" in wanted:
        return "closed"
    if "moved" in topics and "moved" in wanted and (not dest.lanes or lane in dest.lanes):
        return "moved"
    return next((t for t in topics if t in wanted and t not in ("moved", "closed")), None)


def enqueue(event: TicketEvent) -> int:
    """Put `event` in the outbox of each destination that wants it, in the caller's
    transaction, and start posting once that commits. Returns how many."""
    if conf.mode() == "client":
        return 0
    ticket = event.ticket
    topics = topics_of(event, ticket)
    if not topics:
        return 0
    rows = []
    for dest in ChatDestination.objects.filter(enabled=True):
        topic = _wants(dest, topics, ticket.state)
        if topic:
            rows.append(ChatDelivery(destination=dest, event=event, topic=topic))
    if not rows:
        return 0
    ChatDelivery.objects.bulk_create(rows, ignore_conflicts=True)
    if conf.get("CHAT_SEND_INLINE"):
        transaction.on_commit(kick)
    return len(rows)


def _line(event: TicketEvent, include_text: bool) -> str:
    """One line for what happened, as the bell says it; a comment's words only with
    `include_text`."""
    if event.kind == Kind.COMMENT and not include_text:
        return f"{notify._name(event.actor)} commented"
    return notify.summary(event)


def _excerpt(text: str) -> str:
    text = " ".join(mentions.plain(text or "").split())
    return text if len(text) <= EXCERPT else text[: EXCERPT - 1].rstrip() + "…"


@dataclass
class Post:
    """What one message says, before it is shaped for a service."""

    identifier: str
    title: str
    url: str
    lines: list[str]
    excerpt: str
    facts: list[str]
    colour: int
    broadcast: bool  # Slack: show a thread reply in the channel too
    created: bool  # says the ticket was filed, so it must name and link it


def compose(dest: ChatDestination, ticket: DevTicket, rows: list[ChatDelivery]) -> Post:
    events = [r.event for r in rows]
    lines = [_line(e, dest.include_text) for e in events]
    excerpt = ""
    if dest.include_text:
        created = next((e for e in events if e.kind == Kind.CREATED), None)
        if created is not None:
            excerpt = _excerpt(ticket.description)
    facts = [
        ticket.state_name,
        states.PRIORITY_LABELS.get(ticket.priority, ""),
        ticket.assignee.display_name if ticket.assignee else "Unassigned",
    ]
    sources = sorted({e.source for e in events if e.source})
    if sources:
        facts.append("from " + ", ".join(sources))
    if dest.include_text and ticket.context_label:
        facts.append(ticket.context_label)
    return Post(
        identifier=ticket.identifier, title=ticket.title,
        url=digest.ticket_url(ticket.identifier), lines=lines, excerpt=excerpt,
        facts=[f for f in facts if f], colour=COLOURS.get(ticket.state_type, 0x64748B),
        broadcast=any(r.topic == "closed" for r in rows),
        created=any(e.kind == Kind.CREATED for e in events),
    )  # fmt: skip


def slack_message(post: Post, thread_ts: str = "") -> dict:
    name = f"{post.identifier} {slack_escape(post.title)}"
    head = (
        f"*<{post.url}|{post.identifier}>* {slack_escape(post.title)}" if post.url else f"*{name}*"
    )
    lines = "\n".join(slack_escape(line) for line in post.lines)
    text = f"{post.identifier} {post.title}: " + "; ".join(post.lines)
    if thread_ts:
        # A new ticket already in a thread was filed from that message in Slack, which
        # says what it is about but not which ticket it became.
        words = f"{head}\n{lines}" if post.created else lines
        section = {"type": "section", "text": {"type": "mrkdwn", "text": words[:3000]}}
        message = {"text": slack_escape(text)[:3000], "thread_ts": thread_ts, "blocks": [section]}
        if post.broadcast:
            message["reply_broadcast"] = True
        return message
    blocks = [{"type": "section", "text": {"type": "mrkdwn", "text": f"{head}\n{lines}"[:3000]}}]
    if post.excerpt:
        quoted = "\n".join(f"> {ln}" for ln in slack_escape(post.excerpt).splitlines())
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": quoted[:3000]}})
    if post.facts:
        blocks.append({
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": slack_escape(" · ".join(post.facts))[:3000]}],
        })  # fmt: skip
    return {"text": slack_escape(text)[:3000], "blocks": blocks, "unfurl_links": False}


def discord_message(post: Post) -> dict:
    description = "\n".join(discord_escape(line) for line in post.lines)
    if post.excerpt:
        description += "\n\n" + "\n".join(
            f"> {discord_escape(ln)}" for ln in post.excerpt.splitlines()
        )
    embed = {
        "title": f"{post.identifier} {post.title}"[:256],
        "description": description[:4000],
        "color": post.colour,
    }
    if post.url:
        embed["url"] = post.url
    if post.facts:
        embed["footer"] = {"text": " · ".join(post.facts)[:2048]}
    return {"embeds": [embed], "allowed_mentions": {"parse": []}}


def _send(dest: ChatDestination, ticket: DevTicket, post: Post) -> None:
    if dest.kind == ChatDestination.Kind.DISCORD:
        discord_call(dest.discord_url, discord_message(post))
        return
    token = slack_token()
    if not token:
        raise ChatError("No Slack token is set up.")
    thread = ChatThread.objects.filter(destination=dest, ticket=ticket).first()
    message = slack_message(post, thread.ts if thread else "")
    answer = slack_call("chat.postMessage", token, {"channel": dest.slack_channel_id, **message})
    if thread is None and answer.get("ts"):
        ChatThread.objects.get_or_create(
            destination=dest, ticket=ticket, defaults={"ts": str(answer["ts"])}
        )


# --- sending ----------------------------------------------------------------------


def _claim(dest: ChatDestination, now) -> bool:
    """Hold `dest` for this run; False when another run holds it."""
    free = Q(sending_until__isnull=True) | Q(sending_until__lt=now)
    return bool(ChatDestination.objects.filter(free, pk=dest.pk).update(sending_until=now + LEASE))


def _redact(message: str, dest: ChatDestination) -> str:
    """Errors are shown in Settings: never with a secret in them."""
    for secret in (slack_token(), dest.discord_url):
        if secret:
            message = message.replace(secret, "…")
    return message[:300]


def send_destination(dest: ChatDestination, now=None) -> int:
    """Post what is due for `dest`, a message per ticket. Returns messages posted."""
    now = now or timezone.now()
    ChatDelivery.objects.filter(destination=dest, created_at__lt=now - STALE_AFTER).delete()
    due = list(
        ChatDelivery.objects.filter(destination=dest, next_attempt_at__lte=now)
        .select_related("event__actor", "event__ticket__assignee")
        .order_by("created_at", "pk")
    )
    by_ticket: dict[int, list[ChatDelivery]] = defaultdict(list)
    for row in due:
        by_ticket[row.event.ticket_id].append(row)
    posted = 0
    for rows in by_ticket.values():
        ticket = rows[0].event.ticket
        try:
            _send(dest, ticket, compose(dest, ticket, rows))
        except ChatError as exc:
            _failed(dest, rows, exc, now)
            if exc.retry_after is not None:
                break  # the service is throttling: the rest waits for the next run
            continue
        except Exception as exc:  # noqa: BLE001 -- one bad post must not stop the rest
            log.exception("Posting %s to %s failed", ticket.identifier, dest)
            _failed(dest, rows, ChatError(f"Unexpected error: {exc}"), now)
            continue
        ChatDelivery.objects.filter(pk__in=[r.pk for r in rows]).delete()
        posted += 1
    if posted:
        ChatDestination.objects.filter(pk=dest.pk).update(last_ok_at=now)
    return posted


def _failed(dest: ChatDestination, rows: list[ChatDelivery], exc: ChatError, now) -> None:
    message = _redact(str(exc), dest)
    log.warning("Posting to %s failed: %s", dest, message)
    ChatDestination.objects.filter(pk=dest.pk).update(last_error=message, last_error_at=now)
    attempts = max(r.attempts for r in rows) + 1
    if attempts > len(BACKOFF):
        ChatDelivery.objects.filter(pk__in=[r.pk for r in rows]).delete()
        return
    wait = BACKOFF[attempts - 1]
    if exc.retry_after is not None:
        wait = max(wait, timedelta(seconds=exc.retry_after))
    ChatDelivery.objects.filter(pk__in=[r.pk for r in rows]).update(
        attempts=attempts, next_attempt_at=now + wait
    )


def send_due(now=None) -> int:
    """Post everything due, destination by destination; the cron run and the thread
    after a save both call this. Returns messages posted."""
    if conf.mode() == "client":
        return 0
    now = now or timezone.now()
    ids = set(
        ChatDelivery.objects.filter(next_attempt_at__lte=now).values_list(
            "destination_id", flat=True
        )
    )
    posted = 0
    for dest in ChatDestination.objects.filter(pk__in=ids):
        if not _claim(dest, now):
            continue
        try:
            if dest.enabled:
                posted += send_destination(dest, now)
            else:
                ChatDelivery.objects.filter(destination=dest).delete()
        finally:
            ChatDestination.objects.filter(pk=dest.pk).update(sending_until=None)
    return posted


_lock = threading.Lock()
_running = False
_again = False


def _work() -> None:
    """Post what is due, and again for as long as kicks arrive meanwhile."""
    global _again, _running
    while True:
        with _lock:
            _again = False
        try:
            send_due()
        except Exception:  # noqa: BLE001 -- the cron run retries
            log.exception("Posting ticket changes failed")
        with _lock:
            if not _again:
                _running = False
                return


def _in_thread(target) -> None:
    close_old_connections()
    try:
        target()
    finally:
        connections.close_all()  # this thread's own connections only


def run_in_background(target) -> None:
    """Start `target` in a daemon thread. Tests replace this to run it inline."""
    threading.Thread(
        target=_in_thread, args=(target,), name="dev-tickets-chat", daemon=True
    ).start()


def kick() -> None:
    """Post what is due, without holding up the request that saved the change. A
    kick while a run is going makes that run go round once more."""
    global _again, _running
    with _lock:
        if _running:
            _again = True
            return
        _running = True
    try:
        run_in_background(_work)
    except Exception:  # noqa: BLE001 -- e.g. no threads left; the cron run posts it
        log.exception("Could not start posting ticket changes")
        with _lock:
            _running = False


# --- Settings ---------------------------------------------------------------------


def test_post(dest: ChatDestination) -> None:
    """A message saying the destination works; ChatError when it does not."""
    team = str(conf.get("TEAM_NAME"))
    board = digest.board_url()
    if dest.kind == ChatDestination.Kind.DISCORD:
        embed = {"title": f"{team} tickets are connected", "color": COLOURS["completed"],
                 "description": "Ticket changes will be posted here."}  # fmt: skip
        if board:
            embed["url"] = board
        discord_call(dest.discord_url, {"embeds": [embed], "allowed_mentions": {"parse": []}})
        return
    token = slack_token()
    if not token:
        raise ChatError("No Slack token is set up.")
    link = f"<{board}|{slack_escape(team)} tickets>" if board else f"{slack_escape(team)} tickets"
    slack_call("chat.postMessage", token, {
        "channel": dest.slack_channel_id,
        "text": f"{link} are connected: ticket changes will be posted here.",
        "unfurl_links": False,
    })  # fmt: skip
