"""Ticket tools for an AI assistant, as plain definitions any MCP server can register.

Each tool is a name, a description, a JSON-schema for its arguments and a handler
`handler(user, **arguments) -> dict`. The handler checks `CAN_ACCESS` itself and
every write goes through `service`, as the GraphQL mutations do, so a change made by
an assistant is validated, logged and notified exactly like one made by a person.

A refusal raises `service.TicketError` (a `PermissionDenied`) with a message worded
for the model; a host should return it to the model as a tool error.

    from dev_tickets.mcp import register_tools

    register_tools(lambda name, description, schema, handler: server.add_tool(...))

Files move through signed links (`signed.py`) so their bytes stay out of the model's
context. A host that renders MCP content blocks passes `inline_images=True` and sends
`content_blocks(result)`, so `tickets_download` can show a downscaled image.
"""

from __future__ import annotations

import base64
import binascii
import functools
import io
import json
import mimetypes
import shlex
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from django.core.files.base import ContentFile
from django.db.models import Q

from . import conf, service, signed, states
from .models import DevTicket, TicketAttachment, TicketLabel, TicketRelation
from .notify import summary
from .permissions import access_required
from .service import KEEP, TicketError, display_name

INSTRUCTIONS = """\
A product team's issue tracker. A ticket is <PREFIX>-<n>; pass that identifier wherever
a tool asks for a ticket.

States: triage (new, not yet looked at), backlog, todo, in_progress, done, and the
off-board closures canceled and duplicate. Priority: 1 urgent, 2 high, 3 medium,
4 low, 0 none. tickets_team lists who can hold a ticket and the labels in use.

Every ticket has a reporter, and the people subscribed to it (reporter, assignee,
commenters) are told about every change. So: do not move, reassign or comment on a
ticket the user did not ask about, and say what you changed. Before filing, search
with tickets_list to avoid a duplicate; if one exists, comment on it or link the two
instead. When you finish work on a ticket, move it to done and comment with what
changed.

To call someone in, mention them in a description or comment as
@[Their Name](mention:<id>), with the id from tickets_team: they are told they were
mentioned and follow the ticket from then on.

Files: tickets_download gives a short-lived link to an attachment, plus its text or a
picture where it can. If you can run shell commands, fetch the link with curl and open
the file yourself. To attach a file you have on disk, ask tickets_upload_link for a link
and run the curl command it returns; use tickets_attach with content_text for text you
wrote yourself."""


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    input_schema: dict
    handler: Callable[..., dict]
    read_only: bool = True


# --- JSON-schema helpers ------------------------------------------------------


def _string(description: str) -> dict:
    return {"type": "string", "description": description}


def _integer(description: str, minimum: int, maximum: int) -> dict:
    return {"type": "integer", "description": description, "minimum": minimum, "maximum": maximum}


def _enum(description: str, values: list[str]) -> dict:
    return {"type": "string", "description": description, "enum": values}


def _schema(properties: dict, required: tuple[str, ...] = ()) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(required),
        "additionalProperties": False,
    }


KINDS = list(states.RELATION_KINDS)
TICKET = _string("The ticket, e.g. DEV-12.")
LABELS = {"type": "array", "description": "Label names.", "items": _string("A label name.")}


# --- shapes the model reads ---------------------------------------------------


def ticket_brief(t: DevTicket) -> dict:
    return {
        "ticket": t.identifier,
        "title": t.title,
        "state": t.state,
        "priority": states.PRIORITY_LABELS.get(t.priority, ""),
        "assignee": display_name(t.assignee) or None,
        "reporter": display_name(t.reported_by) or None,
        "labels": [lbl.name for lbl in t.labels.all()],
        "created": t.created_at.date().isoformat(),
        "updated": t.updated_at.isoformat(),
    }


def ticket_detail(t: DevTicket) -> dict:
    t = DevTicket.objects.select_related("assignee", "reported_by").get(pk=t.pk)
    links = [
        {"kind": r.kind, "direction": "out", "ticket": r.other.identifier, "title": r.other.title}
        for r in TicketRelation.objects.filter(ticket=t).select_related("other")
    ] + [
        {"kind": r.kind, "direction": "in", "ticket": r.ticket.identifier, "title": r.ticket.title}
        for r in TicketRelation.objects.filter(other=t).select_related("ticket")
    ]
    return {
        **ticket_brief(t),
        "description": t.description,
        "page_url": t.page_url or None,
        "filed_from": t.context_label or None,
        "comments": [
            {"author": display_name(c.author), "at": c.created_at.isoformat(), "body": c.body}
            for c in t.comments.select_related("author")
        ],
        "history": [
            {"at": e.created_at.isoformat(), "what": summary(e)}
            for e in t.events.select_related("actor").exclude(kind="comment")
        ],
        "links": links,
        "followers": sorted(
            display_name(s.person) for s in t.subscriptions.select_related("person")
        ),
        "attachments": [
            {
                "id": str(a.pk),
                "name": a.name,
                "content_type": a.content_type or None,
                "size": a.size,
                "uploaded_by": display_name(a.uploaded_by) or None,
                "at": a.created_at.isoformat(),
            }
            for a in t.attachments.select_related("uploaded_by")
        ],
    }


# --- argument helpers ---------------------------------------------------------


def _as_int(value, name: str) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        raise TicketError(f"{name} must be a whole number.") from None


def _person(text):
    if text in (None, ""):
        return None
    found = service.find_member(str(text))
    if found is None:
        raise TicketError(f"No single team member matches {text!r}; see tickets_team.")
    return found


def _labels(names):
    if names is None:
        return KEEP
    if not isinstance(names, list):
        raise TicketError("labels must be a list of label names.")
    by_name = {lbl.name.lower(): lbl for lbl in TicketLabel.objects.all()}
    missing = [n for n in names if str(n).lower() not in by_name]
    if missing:
        raise TicketError(f"Unknown label(s): {', '.join(map(str, missing))}; see tickets_team.")
    return [by_name[str(n).lower()] for n in names]


# --- handlers -----------------------------------------------------------------


def team(user) -> dict:
    access_required(user)
    return {
        "members": [
            {"id": str(u.pk), "name": display_name(u), "email": getattr(u, "email", "")}
            for u in service.team_members()
        ],
        "states": [
            {"key": s.key, "name": s.name, "on_board": s.on_board} for s in states.all_states()
        ],
        "priorities": [{"value": v, "label": lbl} for v, lbl in states.PRIORITIES],
        "labels": [lbl.name for lbl in TicketLabel.objects.all()],
        "prefix": states.prefix(),
    }


def list_tickets(
    user, search="", state=None, assignee=None, reporter=None, label=None,
    include_closed=False, limit=25,
) -> dict:  # fmt: skip
    access_required(user)
    rows = DevTicket.objects.select_related("assignee", "reported_by").prefetch_related("labels")
    number = states.parse_identifier(search or "")
    if number is not None:
        rows = rows.filter(number=number)
    else:
        for word in str(search or "").split():
            rows = rows.filter(Q(title__icontains=word) | Q(description__icontains=word))
    if state:
        rows = rows.filter(state=state)
    elif not include_closed:
        rows = rows.exclude(state__in=states.closed_keys())
    if assignee:
        rows = (
            rows.filter(assignee__isnull=True)
            if str(assignee).lower() == "none"
            else rows.filter(assignee=_person(assignee))
        )
    if reporter:
        rows = rows.filter(reported_by=_person(reporter))
    if label:
        rows = rows.filter(labels__name__iexact=label)
    limit = max(1, min(_as_int(limit, "limit"), 100))
    found = list(rows.order_by("-number")[:limit])
    return {"count": len(found), "tickets": [ticket_brief(t) for t in found]}


def get_ticket(user, ticket) -> dict:
    access_required(user)
    return ticket_detail(service.ticket_or_refuse(ticket))


def create(
    user, title, description="", priority=3, assignee=None, labels=None, state=None
) -> dict:
    access_required(user)
    ticket = service.create_ticket(
        user=user, title=title, description=description, priority=_as_int(priority, "priority"),
        assignee=_person(assignee), labels=_labels(labels or []), state=state,
    )  # fmt: skip
    return ticket_detail(ticket)


def update(
    user, ticket, title=None, description=None, priority=None, state=None, assignee=None,
    labels=None,
) -> dict:  # fmt: skip
    access_required(user)
    if assignee is None:
        person = KEEP
    elif str(assignee).lower() == "none":
        person = None
    else:
        person = _person(assignee)
    row = service.update_ticket(
        service.ticket_or_refuse(ticket), user,
        title=KEEP if title is None else title,
        description=KEEP if description is None else description,
        priority=KEEP if priority is None else _as_int(priority, "priority"),
        state=KEEP if state is None else state,
        assignee=person, labels=_labels(labels),
    )  # fmt: skip
    return ticket_detail(row)


def comment(user, ticket, body) -> dict:
    access_required(user)
    row = service.ticket_or_refuse(ticket)
    service.add_comment(row, user, body)
    return ticket_detail(row)


@dataclass(frozen=True)
class _Sized:
    """Just enough of an upload for `service.check_upload_size`."""

    size: int


def _filename(filename) -> str:
    name = str(filename or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    if not name:
        raise TicketError("filename must name the file, e.g. screenshot.png.")
    return name[-200:]


def attach(
    user, ticket, filename, content_base64=None, content_text=None, content_type=None
) -> dict:
    access_required(user)
    row = service.ticket_or_refuse(ticket)
    name = _filename(filename)
    if (content_base64 is None) == (content_text is None):
        raise TicketError(
            "Give exactly one of content_text (for text) or content_base64 (for anything else)."
        )
    if content_text is not None:
        data = str(content_text).encode("utf-8")
        service.check_upload_size(_Sized(len(data)))
        guessed = mimetypes.guess_type(name)[0] or "text/plain"
    else:
        text = "".join(str(content_base64).split())
        # Refuse an oversized file before decoding it: base64 is 4 characters per 3 bytes.
        service.check_upload_size(_Sized(len(text) * 3 // 4 - text[-2:].count("=")))
        try:
            data = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            raise TicketError("content_base64 is not valid base64.") from None
        guessed = mimetypes.guess_type(name)[0] or ""
    if not data:
        raise TicketError("The file is empty.")
    upload = ContentFile(data, name=name)
    upload.content_type = content_type or guessed
    service.add_attachment(row, user, upload)
    return ticket_detail(row)


def upload_link(user, ticket, filename, content_type=None) -> dict:
    access_required(user)
    row = service.ticket_or_refuse(ticket)
    name = _filename(filename)
    url = signed.upload_url(row, user, name, str(content_type or "")[:100])
    return {
        "ticket": row.identifier,
        "filename": name,
        "url": url,
        "method": "POST",
        "field": "file",
        "expires_at": signed.expires_at(),
        "single_use": True,
        "max_mb": conf.get("MAX_ATTACHMENT_MB"),
        "curl": f"curl -fsS -F {shlex.quote('file=@' + name)} {shlex.quote(url)}",
        "how": "Run the curl command from the folder holding the file (or change the path "
        "after @). The file is stored under the filename given here. It answers 201 with "
        "the new attachment's id. The link works once and expires after "
        f"{signed.LINK_SECONDS // 60} minutes.",
        **_relative_note(url),
    }


def _relative_note(url: str) -> dict:
    if url.startswith("/"):
        return {"note": "This install's address is not configured (DEV_TICKETS PUBLIC_URL or "
                "BOARD_URL), so the link is a path: prefix it with the site's address."}
    return {}


# Returned as text when they decode as UTF-8, along with every text/* type.
TEXT_TYPES = {
    "application/json", "application/xml", "application/x-yaml", "application/yaml",
    "image/svg+xml", "application/x-ndjson", "application/csv",
}  # fmt: skip
TEXT_CHARS = 100_000
PDF_CHARS = 20_000
# The inline picture: long side and the most bytes of JPEG, so it stays well under what
# an AI client takes in one tool result.
IMAGE_SIDE = 1600
IMAGE_BYTES = 200_000


def preview_image(data: bytes) -> dict | None:
    """The image downscaled to a JPEG of at most `IMAGE_BYTES`:
    `{"data": <base64>, "mimeType": "image/jpeg", "width": .., "height": ..}`.
    None when Pillow is not installed or cannot read it."""
    try:
        from PIL import Image, ImageOps
    except ImportError:
        return None
    try:
        with Image.open(io.BytesIO(data)) as opened:
            image = ImageOps.exif_transpose(opened)
            image.thumbnail((IMAGE_SIDE, IMAGE_SIDE))
            if image.mode in ("RGBA", "LA", "P", "PA"):
                image = image.convert("RGBA")
                flat = Image.new("RGB", image.size, "white")
                flat.paste(image, mask=image.getchannel("A"))
                image = flat
            elif image.mode != "RGB":
                image = image.convert("RGB")
            while True:
                for quality in (80, 70, 60):
                    out = io.BytesIO()
                    image.save(out, "JPEG", quality=quality, optimize=True)
                    if out.tell() <= IMAGE_BYTES:
                        return {
                            "data": base64.b64encode(out.getvalue()).decode("ascii"),
                            "mimeType": "image/jpeg",
                            "width": image.width,
                            "height": image.height,
                        }
                if min(image.size) <= 64:
                    return None
                image = image.resize((image.width * 3 // 4, image.height * 3 // 4))
    except Exception:  # noqa: BLE001 -- a file Pillow cannot read just gets no preview
        return None


def pdf_text(data: bytes) -> tuple[str, bool, bool] | None:
    """The PDF's text (at most `PDF_CHARS`), whether it was cut, and whether any page had
    text at all. None when pypdf is not installed or cannot read it."""
    try:
        from pypdf import PdfReader
    except ImportError:
        return None
    try:
        reader = PdfReader(io.BytesIO(data))
        parts, length, found = [], 0, False
        for number, page in enumerate(reader.pages, 1):
            text = (page.extract_text() or "").strip()
            found = found or bool(text)
            parts.append(f"--- page {number} ---\n{text}")
            length += len(parts[-1])
            if length > PDF_CHARS:
                break
    except Exception:  # noqa: BLE001 -- encrypted or broken: the link still works
        return None
    joined = "\n\n".join(parts)
    cut = length > PDF_CHARS or len(parts) < len(reader.pages)
    return joined[:PDF_CHARS], cut, found


def download(user, attachment, inline_images=False) -> dict:
    access_required(user)
    row = (
        TicketAttachment.objects.filter(pk=attachment).select_related("ticket").first()
        if str(attachment).isdigit()
        else None
    )
    if row is None or not row.file:
        raise TicketError(f"No attachment {attachment}; tickets_get lists a ticket's attachments.")
    url = signed.download_url(row, user)
    shown = {
        "attachment": str(row.pk),
        "ticket": row.ticket.identifier,
        "name": row.name,
        "content_type": row.content_type or None,
        "size": row.size,
        "url": url,
        "expires_at": signed.expires_at(),
        "curl": f"curl -fsS -o {shlex.quote(row.name)} {shlex.quote(url)}",
        **_relative_note(url),
    }
    kind = (row.content_type or mimetypes.guess_type(row.name)[0] or "").split(";")[0]
    kind = kind.strip().lower()
    textual = kind.startswith("text/") or kind in TEXT_TYPES
    if not (textual or kind.startswith("image/") or kind == "application/pdf"):
        return {**shown, "content": "Not shown inline: fetch the url to read it."}
    with row.file.open("rb") as f:
        data = f.read()
    if textual:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return {**shown, "content": "Not valid UTF-8: fetch the url to read it."}
        if len(text) > TEXT_CHARS:
            return {
                **shown, "text": text[:TEXT_CHARS],
                "content": f"Only the first {TEXT_CHARS} characters of {len(text)} are "
                "shown: fetch the url for the rest.",
            }  # fmt: skip
        return {**shown, "text": text}
    if kind == "application/pdf":
        found = pdf_text(data)
        if found is None:
            return {**shown, "content": "Its text could not be read here: fetch the url."}
        text, cut, has_text = found
        if not has_text:
            return {**shown, "content": "The PDF has no text layer (a scan?): fetch the url."}
        note = (
            f"The PDF's text, cut at {PDF_CHARS} characters: fetch the url for all of it."
            if cut else "The PDF's text; fetch the url for its layout and pictures."
        )
        return {**shown, "text": text, "content": note}
    if not inline_images:
        return {**shown, "content": "An image: fetch the url to see it."}
    image = preview_image(data)
    if image is None:
        return {**shown, "content": "An image that could not be previewed: fetch the url."}
    note = (
        f"A {image['width']}x{image['height']} JPEG preview follows as an image; fetch the "
        "url for the original."
    )
    return {**shown, "content": note, "image": image}


def content_blocks(result: dict) -> list[dict]:
    """A tool's result as MCP content blocks: the result as JSON text, then the image
    `tickets_download` returns (when registered with `inline_images=True`)."""
    rest = dict(result)
    image = rest.pop("image", None)
    blocks = [{"type": "text", "text": json.dumps(rest, indent=1, default=str)}]
    if isinstance(image, dict) and image.get("data"):
        blocks.append({"type": "image", "data": image["data"], "mimeType": image["mimeType"]})
    return blocks


def link(user, ticket, other, kind) -> dict:
    access_required(user)
    row = service.ticket_or_refuse(ticket)
    service.add_relation(row, user, service.ticket_or_refuse(other), kind)
    return ticket_detail(row)


def unlink(user, ticket, other) -> dict:
    access_required(user)
    row, that = service.ticket_or_refuse(ticket), service.ticket_or_refuse(other)
    links = row.relations_out.filter(other=that) | row.relations_in.filter(ticket=that)
    if not links.exists():
        raise TicketError(f"{row.identifier} and {that.identifier} are not linked.")
    for relation in list(links):
        service.remove_relation(relation.pk, user)
    return ticket_detail(row)


TOOLS: tuple[Tool, ...] = (
    Tool(
        "team",
        "Who can hold a ticket, the states, priorities and labels.",
        _schema({}),
        team,
    ),
    Tool(
        "list",
        "Tickets, newest first, filtered by any of: words in the title or description, "
        "state, assignee, reporter, label. Closed tickets (done, canceled, duplicate) "
        "only when include_closed is true or a closed state is asked for.",
        _schema({
            "search": _string("Words to find in the title or description, or <PREFIX>-<n>."),
            "state": _string("Only this lane: a state key from team."),
            "assignee": _string("Name, email or 'none' for unassigned."),
            "reporter": _string("Name or email of who raised it."),
            "label": _string("A label name."),
            "include_closed": {
                "type": "boolean",
                "description": "Include done, canceled and duplicate (default false).",
            },
            "limit": _integer("At most this many (default 25, max 100).", 1, 100),
        }),  # fmt: skip
        list_tickets,
    ),
    Tool(
        "get",
        "One ticket in full: description, comments, history, links, followers and "
        "attachments (fetch one's contents with tickets_download).",
        _schema({"ticket": TICKET}, ("ticket",)),
        get_ticket,
    ),
    Tool(
        "create",
        "File a new ticket as the signed-in user, who becomes its reporter. Lands in "
        "triage unless a state is given. Check tickets_list for a duplicate first.",
        _schema({
            "title": _string("Short summary."),
            "description": _string("Markdown: what happened, what was expected, how to reproduce."),
            "priority": _integer("1 urgent, 2 high, 3 medium (default), 4 low, 0 none.", 0, 4),
            "assignee": _string("Name or email of a team member; omit to leave unassigned."),
            "labels": LABELS,
            "state": _string("Starting lane, a state key from team (default: first board lane)."),
        }, ("title",)),  # fmt: skip
        create,
        read_only=False,
    ),
    Tool(
        "update",
        "Change any of title, description, priority, state, assignee or labels; omitted "
        "fields stay as they are. assignee 'none' unassigns. labels replaces the set. "
        "Everyone following the ticket is told.",
        _schema({
            "ticket": TICKET,
            "title": _string("New title."),
            "description": _string("New description (markdown); replaces the old one."),
            "priority": _integer("1 urgent, 2 high, 3 medium, 4 low, 0 none.", 0, 4),
            "state": _string("New lane: a state key from team."),
            "assignee": _string("Name or email of a team member, or 'none'."),
            "labels": {**LABELS, "description": "The full set of label names."},
        }, ("ticket",)),  # fmt: skip
        update,
        read_only=False,
    ),
    Tool(
        "comment",
        "Add a markdown comment as the signed-in user. Everyone following is told; a team "
        "member mentioned as @[Name](mention:<id from tickets_team>) is told they were.",
        _schema(
            {"ticket": TICKET, "body": _string("The comment, in markdown.")}, ("ticket", "body")
        ),
        comment,
        read_only=False,
    ),
    Tool(
        "attach",
        "Attach a file to a ticket as the signed-in user; everyone following is told. "
        "For text (markdown, a log, JSON) send it as content_text. For a small binary file "
        "send content_base64. If you can run shell commands, prefer tickets_upload_link and "
        "curl for any file you have on disk, above all images, PDFs and anything over a few "
        "KB: the bytes then never pass through you. Give exactly one of content_text or "
        "content_base64.",
        _schema({
            "ticket": TICKET,
            "filename": _string("The file's name with its extension, e.g. notes.md."),
            "content_text": _string("The file's contents as text (stored as UTF-8)."),
            "content_base64": _string("The file's contents, base64-encoded."),
            "content_type": _string("MIME type; guessed from filename when omitted."),
        }, ("ticket", "filename")),  # fmt: skip
        attach,
        read_only=False,
    ),
    Tool(
        "upload_link",
        "A one-use upload URL for one file on a ticket, valid 10 minutes, plus the exact curl "
        "command to send it (multipart POST, field `file`). Use this when you can run shell "
        "commands and the file is on disk: screenshots, PDFs, logs of any size. The upload "
        "is recorded as the signed-in user, exactly like attaching it in the board, within "
        "the same size limit.",
        _schema({
            "ticket": TICKET,
            "filename": _string("The name to store it under, with its extension."),
            "content_type": _string("MIME type; guessed from filename when omitted."),
        }, ("ticket", "filename")),  # fmt: skip
        upload_link,
        read_only=False,
    ),
    Tool(
        "download",
        "One attachment, by its id from tickets_get. Always returns a signed url (valid 10 "
        "minutes, no login needed) and a curl command to save the file: if you can run "
        "shell commands, fetch it and open the file with your own tools. The result also "
        "carries what can be shown inline: text files as text, a PDF's extracted text "
        "(capped), and an image as a downscaled picture where this server supports it. "
        "Anything else is the link only.",
        _schema({"attachment": _string("The attachment's id.")}, ("attachment",)),
        download,
    ),
    Tool(
        "link",
        "Relate ticket to other: related, blocks (ticket blocks other) or duplicate "
        "(ticket duplicates other, which also closes ticket as duplicate).",
        _schema(
            {"ticket": TICKET, "other": _string("The other ticket."), "kind": _enum("How.", KINDS)},
            ("ticket", "other", "kind"),
        ),
        link,
        read_only=False,
    ),
    Tool(
        "unlink",
        "Remove every link between ticket and other, either direction.",
        _schema({"ticket": TICKET, "other": _string("The other ticket.")}, ("ticket", "other")),
        unlink,
        read_only=False,
    ),
)


CLIENT_REFUSAL = (
    "dev_tickets is in client mode: tickets live on the hub. "
    "Connect AI assistants to the hub's MCP server instead."
)


def _on_hub(handler: Callable[..., dict]) -> Callable[..., dict]:
    """Refuse at call time once Settings has made this install a client."""

    @functools.wraps(handler)
    def run(*args, **kwargs) -> dict:
        from . import conf

        if conf.mode() == "client":
            raise TicketError(CLIENT_REFUSAL)
        return handler(*args, **kwargs)

    return run


def register_tools(
    register: Callable[[str, str, dict, Callable[..., dict]], Any], prefix: str = "tickets_",
    inline_images: bool = False,
) -> list[str]:
    """Hand every tool to the host's `register(name, description, input_schema, handler)`.
    Returns the names registered.

    `inline_images=True` makes `tickets_download` put a downscaled image in its result
    under `"image"`. Pass it only if the host turns results into content blocks with
    `content_blocks`, so the picture reaches the model as an image block; a host that
    sends the whole result as JSON text would hand the model base64 instead.

    Not in client mode: tickets live on the hub, so connect assistants to the hub. Hosts
    register at import, before a database may be reached, so only a mode fixed in
    `DEV_TICKETS` is refused here; one chosen in Settings is refused when a tool runs."""
    from django.core.exceptions import ImproperlyConfigured

    from . import conf

    if conf.locked("MODE") and conf.mode() == "client":
        raise ImproperlyConfigured(CLIENT_REFUSAL)
    names = []
    for tool in TOOLS:
        name = f"{prefix}{tool.name}"
        handler = tool.handler
        if handler is download and inline_images:
            handler = functools.partial(download, inline_images=True)
            functools.update_wrapper(handler, download)
        register(name, tool.description, tool.input_schema, _on_hub(handler))
        names.append(name)
    return names
