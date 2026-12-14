"""Tickets filed from Slack: the "Create ticket" shortcut in a message's ⋯ menu.

Slack posts here (`devtickets/slack/interactions/`) twice. Picking the shortcut sends
the message, and the answer is a form (a modal) filled in from it; submitting the form
files the ticket through `service.create_ticket` and shows its link. `chat.py` is the
other direction, ticket changes going out, and its Slack calls are reused here.

Who is asking. There is no session: a request is Slack's if it carries the signature
made with the app's signing secret (`SLACK_SIGNING_SECRET`), and the person is whoever
Slack says clicked, matched on their Slack email. Being in the workspace is not access:
a local user must pass `CAN_ACCESS`, and on a hub somebody known only through a client
must be on that client's team (`person_for`). Checked when the form opens and again
when it is submitted.

Slack waits three seconds for each answer and a form can only be opened within three
seconds of the click, so the calls made here have short timeouts of their own, people
are looked up in parallel, and the title offered is the message's first line rather
than one written by a model.

The ticket and its `SlackSource` (the message and form it came from) are saved in one
transaction, so a form sent twice files one ticket. In a channel that is also a
destination the message becomes the ticket's thread (`ChatThread`): the confirmation
and every later change reply under it, through `chat`'s outbox.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from . import chat, conf, digest, people, service, states, titles
from .actor import Actor
from .models import (
    ChatDelivery,
    ChatDestination,
    ChatThread,
    DevTicket,
    Person,
    SlackSource,
    TicketEvent,
    TicketLabel,
)
from .permissions import can_access

log = logging.getLogger(__name__)

SOURCE = "Slack"
CALLBACK = "dev_tickets_create"
# A request signed longer ago than this is a replay.
MAX_AGE = 60 * 5
# Two calls in a row must fit in Slack's three seconds.
LOOKUP_TIMEOUT = 1.2
OPEN_TIMEOUT = 1.5
# People mentioned in a message whose names are looked up; the rest read "@someone".
MAX_MENTIONS = 8
# Slack's own limits: a text input's value, a select's options, an option's label.
MAX_INPUT = 3000
MAX_OPTIONS = 100
MAX_OPTION = 75


class Refused(Exception):
    """Why somebody cannot file, worded for them."""


# --- is it Slack? -----------------------------------------------------------------


def signing_secret() -> str:
    return str(conf.get("SLACK_SIGNING_SECRET") or "").strip()


def enabled() -> bool:
    """Tickets live here, and both halves of the Slack app are set up."""
    return conf.mode() != "client" and bool(signing_secret() and chat.slack_token())


def signed_by_slack(request: HttpRequest, secret: str) -> bool:
    """Slack's v0 scheme: an HMAC of the timestamp and the raw body."""
    stamp = request.headers.get("X-Slack-Request-Timestamp", "")
    given = request.headers.get("X-Slack-Signature", "")
    if not re.fullmatch(r"[0-9]{1,12}", stamp) or abs(time.time() - int(stamp)) > MAX_AGE:
        return False
    base = b"v0:" + stamp.encode() + b":" + request.body
    expected = "v0=" + hmac.new(secret.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), given.encode())


# --- who is it? -------------------------------------------------------------------


def slack_user(user_id: str, token: str) -> dict:
    """Runs in threads too, so it is handed the token and never reads the database."""
    return chat.slack_call(
        "users.info", token, {"user": user_id}, get=True, timeout=LOOKUP_TIMEOUT
    ).get("user") or {}  # fmt: skip


def slack_name(user_id: str, token: str) -> str:
    try:
        user = slack_user(user_id, token)
    except chat.ChatError:
        return ""
    return str((user.get("profile") or {}).get("display_name") or user.get("real_name") or "")


def slack_email(user: dict) -> str:
    """The address Slack vouches for, or Refused."""
    if user.get("deleted") or user.get("is_bot") or user.get("is_email_confirmed") is False:
        raise Refused("Slack has no confirmed email address for you.")
    email = people.normalise_email((user.get("profile") or {}).get("email"))
    if not email:
        raise Refused(
            "Slack did not share your email address, so you cannot be matched to the board. "
            "The Slack app needs the users:read.email scope."
        )
    return email


def person_for(email: str) -> Person:
    """The person this address may file as, or Refused.

    A local account decides by itself, even when it says no: an inactive one is not
    given a second chance as a remote person with the same address.
    """
    refused = Refused(f"{email} does not have access to {conf.get('TEAM_NAME')} tickets.")
    users = get_user_model()
    field = users.get_email_field_name()
    local = list(users.objects.filter(**{f"{field}__iexact": email}))
    if local:
        allowed = [u for u in local if u.is_active and can_access(u)]
        if len(allowed) != 1:  # nobody, or two accounts and no telling which
            raise refused
        return people.for_user(allowed[0])
    if conf.mode() == "hub":
        person = Person.objects.filter(email=email, user=None, is_team=True).first()
        if person is not None:
            return person
    raise refused


# --- what the message says --------------------------------------------------------

_USER = re.compile(r"<@([A-Z0-9]+)(?:\|([^>]*))?>")
_CODE = re.compile(r"(```.*?```|`[^`\n]+`)", re.S)
_REF = re.compile(r"<([^<>\s|][^<>|]*)(?:\|([^<>]*))?>")


def message_text(message: dict) -> str:
    """The message's words; for an app's message without any, its attachments'."""
    text = str(message.get("text") or "")
    if text.strip():
        return text
    parts = [
        str(a.get("text") or a.get("fallback") or "")
        for a in message.get("attachments") or []
        if isinstance(a, dict)
    ]
    return "\n\n".join(p for p in parts if p.strip())


def mentioned_ids(text: str) -> list[str]:
    """People named in the message without a label, to be looked up."""
    return list(dict.fromkeys(m[1] for m in _USER.finditer(text) if not m[2]))[:MAX_MENTIONS]


def _unescape(text: str) -> str:
    return text.replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&")


def markdown(text: str, names: dict[str, str]) -> str:
    """Slack's mrkdwn as the markdown tickets are written in."""

    def ref(match: re.Match, linked: bool) -> str:
        target, label = match[1], match[2] or ""
        if target.startswith("@"):
            return "@" + (label or names.get(target[1:]) or "someone").lstrip("@")
        if target.startswith("#"):
            return "#" + (label or "channel")
        if target.startswith("!"):  # <!here>, <!subteam^S1|@eng>, <!date^…|Friday>
            return label or "@" + target[1:].split("^")[0]
        if target.startswith("mailto:") or not label or label == target:
            return label or target
        return f"[{label}]({target})" if linked else label

    out = []
    for i, part in enumerate(_CODE.split(text)):
        if i % 2:  # code: references made readable, nothing else touched
            part = _REF.sub(lambda m: ref(m, False), part)
            if part.startswith("```"):  # markdown wants the fences on lines of their own
                part = "\n```\n" + part[3:-3].strip("\n") + "\n```\n"
        else:
            part = re.sub(r"(?<![\w*])\*(?=\S)([^*\n]+?)(?<=\S)\*(?![\w*])", r"**\1**", part)
            part = re.sub(r"(?<![\w~])~(?=\S)([^~\n]+?)(?<=\S)~(?![\w~])", r"~~\1~~", part)
            part = re.sub(r"^(\s*)• ", r"\1- ", part, flags=re.M)
            part = _REF.sub(lambda m: ref(m, True), part)
        out.append(_unescape(part))
    return "".join(out).strip()


def permalink(origin: dict) -> str:
    """The message's address, made here: asking Slack for it takes a call, and is
    refused for channels the bot is not in."""
    domain, channel, ts = origin["domain"], origin["channel"], origin["ts"]
    if not re.fullmatch(r"[a-z0-9.-]+", domain) or not channel or not ts:
        return ""
    url = f"https://{domain}.slack.com/archives/{channel}/p{ts.replace('.', '')}"
    thread = origin["thread"]
    return f"{url}?thread_ts={thread}&cid={channel}" if thread and thread != ts else url


def origin_of(payload: dict) -> dict:
    """Where the message is, carried through the form in its `private_metadata`."""
    message = payload.get("message") or {}
    channel = payload.get("channel") or {}
    name = str(channel.get("name") or "")
    # What Slack calls a conversation that has no name of its own.
    if name in ("directmessage", "privategroup") or name.startswith("mpdm-"):
        name = ""
    return {
        "domain": str((payload.get("team") or {}).get("domain") or "").lower(),
        "channel": str(channel.get("id") or ""),
        "name": name[:100],
        "ts": str(payload.get("message_ts") or message.get("ts") or ""),
        "thread": str(message.get("thread_ts") or ""),
    }


# --- views ------------------------------------------------------------------------


def _plain(text: str) -> dict:
    return {"type": "plain_text", "text": text, "emoji": False}


def _section(text: str) -> dict:
    return {"type": "section", "text": {"type": "mrkdwn", "text": text[:3000]}}


def _context(text: str) -> dict:
    return {"type": "context", "elements": [{"type": "mrkdwn", "text": text[:3000]}]}


def notice(title: str, text: str) -> dict:
    """A modal that only says something. `text` is mrkdwn: escape what people typed."""
    return {
        "type": "modal", "title": _plain(title), "close": _plain("Close"),
        "blocks": [_section(text)],
    }  # fmt: skip


def _ticket_link(ticket: DevTicket) -> str:
    url = digest.ticket_url(ticket.identifier)
    name = f"<{url}|{ticket.identifier}>" if url else ticket.identifier
    return f"*{name}* {chat.slack_escape(ticket.title)}"


def _option(value, label: str) -> dict:
    return {"text": _plain((label or "?")[:MAX_OPTION]), "value": str(value)}


def _select(key: str, label: str, options: list[dict], chosen=None, *, many=False) -> dict:
    element = {
        "type": "multi_static_select" if many else "static_select",
        "action_id": key, "options": options[:MAX_OPTIONS],
    }  # fmt: skip
    initial = next((o for o in element["options"] if o["value"] == str(chosen)), None)
    if initial and not many:
        element["initial_option"] = initial
    block = {
        "type": "input", "block_id": key, "optional": key != "priority",
        "label": _plain(label), "element": element,
    }  # fmt: skip
    if len(options) > MAX_OPTIONS:
        block["hint"] = _plain(f"The first {MAX_OPTIONS}; choose another on the board.")
    return block


def form(text: str, origin: dict, files: bool) -> dict:
    """The ticket form, filled in from the message."""
    title = {"type": "plain_text_input", "action_id": "title", "max_length": service.MAX_TITLE}
    words = {
        "type": "plain_text_input", "action_id": "description", "multiline": True,
        "max_length": MAX_INPUT,
    }  # fmt: skip
    if text:
        bare = re.sub(r"\*\*|~~|`", "", re.sub(r"\[([^\[\]]*)\]\([^()\s]*\)", r"\1", text))
        if first := titles.first_line(bare):  # a title is plain text
            title["initial_value"] = first
        words["initial_value"] = text if len(text) <= MAX_INPUT else text[: MAX_INPUT - 1] + "…"
    blocks = []
    earlier = (
        SlackSource.objects.filter(channel_id=origin["channel"], message_ts=origin["ts"])
        .select_related("ticket").order_by("-pk").first()
    )  # fmt: skip
    if earlier is not None:
        blocks.append(_context(f"Already filed from this message: {_ticket_link(earlier.ticket)}"))
    blocks += [
        {"type": "input", "block_id": "title", "label": _plain("Title"), "element": title},
        {"type": "input", "block_id": "description", "optional": True,
         "label": _plain("Description"), "element": words},
        _select("priority", "Priority", [_option(k, v) for k, v in states.PRIORITIES], 3),
    ]  # fmt: skip
    team = list(service.team_members())
    if team:
        assignee = service.default_assignee()
        blocks.append(_select(
            "assignee", "Assignee", [_option(p.pk, p.display_name) for p in team],
            assignee.pk if assignee else None,
        ))  # fmt: skip
    labels = list(TicketLabel.objects.all())
    if labels:
        blocks.append(
            _select("labels", "Labels", [_option(lb.pk, lb.name) for lb in labels], many=True)
        )
    note = "The ticket links back to the message."
    if files:
        note += " Its files stay in Slack."
    blocks.append(_context(note))
    return {
        "type": "modal", "callback_id": CALLBACK, "title": _plain("Create ticket"),
        "submit": _plain("Create"), "close": _plain("Cancel"),
        "private_metadata": json.dumps(origin), "blocks": blocks,
    }  # fmt: skip


# --- the shortcut was picked ------------------------------------------------------


def _form_for(payload: dict) -> dict:
    """The modal to open: the form, or why there is none."""
    message = payload.get("message") or {}
    text = message_text(message)
    clicker = str((payload.get("user") or {}).get("id") or "")
    token = chat.slack_token()

    mentioned = mentioned_ids(text)
    with ThreadPoolExecutor(max_workers=MAX_MENTIONS) as pool:
        looked_up = pool.map(lambda user_id: slack_name(user_id, token), mentioned)
        person_for(slack_email(slack_user(clicker, token)))
        names = dict(zip(mentioned, looked_up, strict=True))
    return form(markdown(text, names), origin_of(payload), bool(message.get("files")))


def shortcut(payload: dict) -> HttpResponse:
    try:
        view = _form_for(payload)
    except Refused as exc:
        view = notice("Not filed", chat.slack_escape(str(exc)))
    except chat.ChatError as exc:
        log.warning("Looking up who used the Slack shortcut failed: %s", exc)
        view = notice("Not filed", f"Could not check who you are. {chat.slack_escape(str(exc))}")
    try:
        chat.slack_call(
            "views.open", chat.slack_token(),
            {"trigger_id": str(payload.get("trigger_id") or ""), "view": view},
            timeout=OPEN_TIMEOUT,
        )  # fmt: skip
    except chat.ChatError as exc:
        # An error status makes Slack tell the person the shortcut did not work.
        log.warning("Opening the Slack ticket form failed: %s", exc)
        return HttpResponse(status=502)
    return HttpResponse()


# --- the form was submitted -------------------------------------------------------


def _answers(view: dict) -> dict:
    """The form's fields: text for inputs, a value or list of values for selects."""
    found = {}
    for block in ((view.get("state") or {}).get("values") or {}).values():
        for key, field in block.items():
            if "selected_options" in field:
                found[key] = [o["value"] for o in field["selected_options"] or []]
            elif "selected_option" in field:
                found[key] = (field["selected_option"] or {}).get("value")
            else:
                found[key] = field.get("value") or ""
    return found


def _thread(ticket: DevTicket, origin: dict) -> bool:
    """Make the message the ticket's thread in each destination on its channel, and
    queue the confirmation there. False when no destination will post it."""
    thread = origin["thread"] or origin["ts"]
    event = ticket.events.filter(kind=TicketEvent.Kind.CREATED).first()
    posted = False
    for dest in ChatDestination.objects.filter(
        kind=ChatDestination.Kind.SLACK, slack_channel_id=origin["channel"]
    ):
        ChatThread.objects.get_or_create(
            destination=dest, ticket=ticket, defaults={"ts": thread}
        )
        if dest.enabled:
            # Whether or not it posts new tickets: somebody in this channel asked.
            ChatDelivery.objects.get_or_create(
                destination=dest, event=event, defaults={"topic": "created"}
            )
            posted = True
    return posted


def _reply(ticket: DevTicket, origin: dict, who: str) -> None:
    """Say so under the message, in a channel that is not a destination. Best effort:
    the form has already shown the link, and the bot may not be in the channel."""
    try:
        chat.slack_call("chat.postMessage", chat.slack_token(), {
            "channel": origin["channel"], "thread_ts": origin["thread"] or origin["ts"],
            "text": f"{_ticket_link(ticket)}\n{chat.slack_escape(who)} filed this as a ticket.",
            "unfurl_links": False,
        })  # fmt: skip
    except chat.ChatError as exc:
        log.info("Could not reply in Slack about %s: %s", ticket.identifier, exc)


def _after_commit(ticket: DevTicket, origin: dict, who: str, queued: bool) -> None:
    if not conf.get("CHAT_SEND_INLINE"):
        return  # no threads on this host: cron posts what is queued
    if queued:
        chat.kick()
    else:
        chat.run_in_background(lambda: _reply(ticket, origin, who))


def file_ticket(person: Person, view: dict) -> DevTicket:
    """The ticket this form asks for, or the one it already filed."""
    view_id = str(view.get("id") or "")
    origin = {
        key: str(value)
        for key, value in json.loads(view.get("private_metadata") or "{}").items()
    }
    answers = _answers(view)
    assignee, labels = answers.get("assignee"), answers.get("labels") or []
    try:
        with transaction.atomic():
            earlier = SlackSource.objects.filter(view_id=view_id).first()
            if earlier is not None:
                return earlier.ticket
            ticket = service.create_ticket(
                user=Actor(person=person, source=SOURCE),
                title=answers.get("title", ""), description=answers.get("description", ""),
                priority=int(answers.get("priority") or 3),
                assignee=service.member_or_refuse(assignee) if assignee else None,
                labels=service.labels_or_refuse(labels), page_url=permalink(origin),
                context_label=f"#{origin['name']}" if origin["name"] else "",
            )  # fmt: skip
            SlackSource.objects.create(
                ticket=ticket, channel_id=origin["channel"], message_ts=origin["ts"],
                view_id=view_id,
            )  # fmt: skip
            queued = _thread(ticket, origin)
            transaction.on_commit(
                lambda: _after_commit(ticket, origin, person.display_name, queued)
            )
            return ticket
    except IntegrityError:
        # The same form, sent twice at once: the other request filed it.
        earlier = SlackSource.objects.filter(view_id=view_id).first()
        if earlier is None:
            raise
        return earlier.ticket


def _update(view: dict) -> JsonResponse:
    return JsonResponse({"response_action": "update", "view": view})


def submission(payload: dict) -> HttpResponse:
    try:
        person = person_for(slack_email(slack_user(str(payload["user"]["id"]), chat.slack_token())))
        ticket = file_ticket(person, payload["view"])
    except Refused as exc:
        return _update(notice("Not filed", chat.slack_escape(str(exc))))
    except chat.ChatError as exc:
        # The form stays open with what was typed, to be sent again.
        return JsonResponse({"response_action": "errors", "errors": {
            "title": f"Could not check who you are; try again. {exc}"[:2000],
        }})  # fmt: skip
    except PermissionDenied as exc:  # a TicketError: what is wrong with the ticket
        return JsonResponse({"response_action": "errors", "errors": {"title": str(exc)}})
    return _update(notice("Ticket created", _ticket_link(ticket)))


# --- the endpoint -----------------------------------------------------------------


@csrf_exempt
@require_POST
def interactions(request: HttpRequest) -> HttpResponse:
    """Slack's Interactivity Request URL. 404 until the shortcut is set up."""
    if not enabled():
        raise Http404
    if not signed_by_slack(request, signing_secret()):
        log.warning("A request to the Slack shortcut's address was not signed by Slack.")
        return HttpResponse("Bad signature.", status=401)
    try:
        payload = json.loads(request.POST.get("payload") or "{}")
    except ValueError:
        return HttpResponse("Bad payload.", status=400)
    kind = payload.get("type")
    # An app has one address for everything interactive; the rest is not ours.
    if kind == "message_action":
        return shortcut(payload)
    if kind == "view_submission" and payload["view"].get("callback_id") == CALLBACK:
        return submission(payload)
    return HttpResponse()
