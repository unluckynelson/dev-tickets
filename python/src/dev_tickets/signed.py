"""Signed file links, so an AI assistant can move a file without its bytes passing
through the model.

An MCP tool hands out a short-lived URL; a client with a shell fetches or sends the
file with `curl`, with no session cookie and no CSRF token. The signature is the whole
credential, so each token is narrow:

- A download token names one attachment and the user who asked. It reveals that one
  file and nothing else, and it can be fetched again until it expires.
- An upload token names one ticket, the filename and the user who asked, and it can be
  spent once (`UsedUploadLink`). The file goes through `service.add_attachment` as that
  user, so history, followers and notifications behave as for any upload.

Both expire after `LINK_SECONDS`, and the user must still pass `CAN_ACCESS` when the link
is used. Different salts keep a download token from opening the upload endpoint and the
other way round. A bad, expired or spent token is answered 403 or 410, never 500.

The links point at this install (`PUBLIC_URL`, else `BOARD_URL`'s origin) and live
under `devtickets-files/`, so a proxy that already sends that prefix to Django needs no
change. A client install never issues them (`register_tools` refuses client mode) and
answers 404 to them, because the files are on the hub.
"""

from __future__ import annotations

import mimetypes
import secrets
from datetime import timedelta
from urllib.parse import urlsplit

from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from . import conf, service
from .models import DevTicket, TicketAttachment, UsedUploadLink
from .permissions import can_access

LINK_SECONDS = 600
DOWNLOAD_SALT = "dev_tickets.signed.download"
UPLOAD_SALT = "dev_tickets.signed.upload"


class Refused(Exception):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


# --- making links -------------------------------------------------------------


def origin() -> str:
    """`https://host` the links start with; "" when neither setting gives one."""
    for value in (conf.get("PUBLIC_URL"), conf.get("BOARD_URL")):
        parts = urlsplit(str(value or "").strip())
        if parts.scheme in ("http", "https") and parts.netloc:
            return f"{parts.scheme}://{parts.netloc}"
    return ""


def _url(name: str, token: str) -> str:
    return origin() + reverse(name, args=[token])


def expires_at() -> str:
    return (timezone.now() + timedelta(seconds=LINK_SECONDS)).isoformat(timespec="seconds")


def download_url(attachment: TicketAttachment, user) -> str:
    token = signing.dumps({"a": attachment.pk, "u": str(user.pk)}, salt=DOWNLOAD_SALT)
    return _url("dev_tickets_signed_download", token)


def upload_url(ticket: DevTicket, user, filename: str, content_type: str = "") -> str:
    payload = {
        "t": ticket.pk, "u": str(user.pk), "n": filename, "c": content_type,
        "k": secrets.token_urlsafe(16),
    }  # fmt: skip
    return _url("dev_tickets_signed_upload", signing.dumps(payload, salt=UPLOAD_SALT))


# --- reading links ------------------------------------------------------------


def _read(token: str, salt: str) -> dict:
    try:
        payload = signing.loads(token, salt=salt, max_age=LINK_SECONDS)
    except signing.SignatureExpired:
        raise Refused("This link has expired; ask for a new one.", 410) from None
    except signing.BadSignature:
        raise Refused("This link is not valid.", 403) from None
    if not isinstance(payload, dict) or not isinstance(payload.get("u"), str):
        raise Refused("This link is not valid.", 403)
    return payload


def _user(payload: dict):
    """Who asked for the link, if they may still use dev tickets."""
    user = get_user_model().objects.filter(pk=payload["u"]).first()
    if user is None or not getattr(user, "is_active", True) or not can_access(user):
        raise Refused("You no longer have access to dev tickets.", 403)
    return user


def _refusal(exc: Refused) -> JsonResponse:
    return JsonResponse({"problems": [str(exc)]}, status=exc.status)


def _here() -> None:
    if conf.mode() == "client":
        raise Http404  # the files are on the hub


# --- views --------------------------------------------------------------------


@require_GET
def download(request: HttpRequest, token: str) -> HttpResponse:
    """`GET devtickets-files/signed/download/<token>/`: the one attachment it names."""
    from .views import serve

    _here()
    try:
        payload = _read(token, DOWNLOAD_SALT)
        if not isinstance(payload.get("a"), int):
            raise Refused("This link is not valid.", 403)
        _user(payload)
    except Refused as exc:
        return _refusal(exc)
    attachment = TicketAttachment.objects.filter(pk=payload["a"]).first()
    if attachment is None or not attachment.file:
        return _refusal(Refused("That attachment no longer exists.", 404))
    response = serve(attachment, download=request.GET.get("download") == "1")
    response["Cache-Control"] = "private, no-store"
    response["Referrer-Policy"] = "no-referrer"
    return response


@csrf_exempt
@require_POST
def upload(request: HttpRequest, token: str) -> JsonResponse:
    """`POST devtickets-files/signed/upload/<token>/` with one multipart `file`."""
    _here()
    try:
        payload = _read(token, UPLOAD_SALT)
        if not isinstance(payload.get("t"), int) or not payload.get("k") or not payload.get("n"):
            raise Refused("This link is not valid.", 403)
        user = _user(payload)
    except Refused as exc:
        return _refusal(exc)
    ticket = DevTicket.objects.filter(pk=payload["t"]).first()
    if ticket is None:
        return _refusal(Refused("That ticket no longer exists.", 404))
    files = request.FILES.getlist("file")
    if len(files) != 1:
        return _refusal(Refused("Send exactly one file, in the multipart field `file`.", 400))
    upload = files[0]
    try:
        service.check_upload_size(upload)
    except PermissionDenied as exc:
        return _refusal(Refused(str(exc), 413))
    upload.name = payload["n"]
    upload.content_type = (
        payload.get("c") or mimetypes.guess_type(payload["n"])[0]
        or upload.content_type or "application/octet-stream"
    )  # fmt: skip
    try:
        with transaction.atomic():
            # Spent and saved together: a refused file leaves the link usable.
            UsedUploadLink.objects.create(nonce=payload["k"])
            attachment = service.add_attachment(ticket, user, upload)
    except IntegrityError:
        return _refusal(Refused("This link has already been used; ask for a new one.", 410))
    except PermissionDenied as exc:
        return _refusal(Refused(str(exc), 400))
    cutoff = timezone.now() - timedelta(seconds=2 * LINK_SECONDS)
    UsedUploadLink.objects.filter(used_at__lt=cutoff).delete()
    return JsonResponse(
        {
            "problems": [], "attachment": str(attachment.pk), "ticket": ticket.identifier,
            "name": attachment.name, "size": attachment.size,
        },
        status=201,
    )  # fmt: skip
