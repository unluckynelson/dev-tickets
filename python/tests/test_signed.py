"""Signed file links (`signed.py`) and what the assistant tools hand out around them:
a link reaches one file, works with no session, expires, and an upload link is spent
once and goes through the service like any upload."""

import base64
import io
import json
import time
from urllib.parse import urlsplit

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from PIL import Image

from dev_tickets import people, service, signed
from dev_tickets.mcp import IMAGE_BYTES, IMAGE_SIDE, content_blocks, preview_image, register_tools
from dev_tickets.models import TicketAttachment, TicketEvent, TicketNotification
from tests.conftest import PNG

pytestmark = pytest.mark.django_db


@pytest.fixture
def server():
    tools = {}
    register_tools(lambda name, description, schema, handler: tools.__setitem__(name, handler))
    return tools


@pytest.fixture
def anonymous():
    """No session and CSRF enforced, as curl meets the endpoints."""
    return Client(enforce_csrf_checks=True)


def path(url: str) -> str:
    return urlsplit(url).path


def attach(server, user, name="clock.png", data=PNG, content_type=None) -> TicketAttachment:
    server["tickets_attach"](
        user, ticket="APP-1", filename=name, content_base64=base64.b64encode(data).decode(),
        content_type=content_type,
    )  # fmt: skip
    return TicketAttachment.objects.order_by("-pk").first()


def in_the_past(monkeypatch, make):
    """`make()` as if run eleven minutes ago."""
    real = time.time
    with monkeypatch.context() as m:
        m.setattr(time, "time", lambda: real() - signed.LINK_SECONDS - 60)
        return make()


def png(width, height, mode="RGB", noise=False) -> bytes:
    if noise:
        import os

        image = Image.frombytes(mode, (width, height), os.urandom(width * height * len(mode)))
    else:
        image = Image.new(mode, (width, height), (200, 30, 30, 128)[: len(mode)])
    out = io.BytesIO()
    image.save(out, "PNG")
    return out.getvalue()


# --- download links -----------------------------------------------------------


def test_a_download_link_serves_its_file_with_no_session(server, lead, anonymous):
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead)
    got = server["tickets_download"](lead, attachment=str(attachment.pk))
    assert got["url"].startswith("https://app.example.com/devtickets-files/signed/download/")
    assert got["url"] in got["curl"] and got["expires_at"]

    response = anonymous.get(path(got["url"]))
    assert response.status_code == 200
    assert b"".join(response.streaming_content) == PNG
    assert response["Content-Type"] == "image/png"
    assert response["Cache-Control"] == "private, no-store"
    # Reusable until it expires: curl may retry.
    assert anonymous.get(path(got["url"])).status_code == 200


def test_public_url_overrides_the_board_origin(server, lead, settings):
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "PUBLIC_URL": "https://api.example.org/x"}
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead)
    url = server["tickets_download"](lead, attachment=str(attachment.pk))["url"]
    assert url.startswith("https://api.example.org/devtickets-files/signed/download/")


def test_an_unsafe_type_still_downloads_rather_than_renders(server, lead, anonymous):
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead, "x.html", b"<script>alert(1)</script>", "text/html")
    response = anonymous.get(path(signed.download_url(attachment, lead)))
    assert response.status_code == 200
    assert response["Content-Type"] == "application/octet-stream"
    assert response["Content-Disposition"].startswith("attachment")


def test_an_expired_download_link_is_gone(server, lead, anonymous, monkeypatch):
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead)
    url = in_the_past(monkeypatch, lambda: signed.download_url(attachment, lead))
    response = anonymous.get(path(url))
    assert response.status_code == 410 and "expired" in response.json()["problems"][0]


def test_a_tampered_link_is_refused(server, lead, anonymous):
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead)
    url = path(signed.download_url(attachment, lead))
    assert anonymous.get(url[:-3] + "xx/").status_code == 403
    assert anonymous.get("/devtickets-files/signed/download/nonsense/").status_code == 403


def test_one_attachments_link_cannot_reach_another(server, lead, anonymous):
    service.create_ticket(user=lead, title="Crash")
    mine = attach(server, lead, "mine.txt", b"mine", "text/plain")
    other = attach(server, lead, "other.txt", b"other", "text/plain")
    token = path(signed.download_url(mine, lead)).split("/")[-2]
    # Rewrite the payload to name the other attachment, keeping the signature.
    payload, rest = token.split(":", 1)
    data = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    data["a"] = other.pk
    forged = base64.urlsafe_b64encode(json.dumps(data, separators=(",", ":")).encode())
    forged_token = forged.decode().rstrip("=") + ":" + rest
    response = anonymous.get(f"/devtickets-files/signed/download/{forged_token}/")
    assert response.status_code == 403
    # And a download token opens no upload.
    response = anonymous.post(
        f"/devtickets-files/signed/upload/{token}/",
        {"file": SimpleUploadedFile("a.txt", b"x")},
    )
    assert response.status_code == 403


def test_a_link_dies_with_its_users_access(server, lead, anonymous, settings):
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead)
    url = path(signed.download_url(attachment, lead))
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "CAN_ACCESS": lambda user: False}
    assert anonymous.get(url).status_code == 403


def test_a_deleted_attachment_answers_404(server, lead, anonymous):
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead)
    url = path(signed.download_url(attachment, lead))
    service.delete_attachment(attachment.pk, lead)
    assert anonymous.get(url).status_code == 404


def test_a_client_install_serves_no_signed_links(server, lead, anonymous, settings):
    service.create_ticket(user=lead, title="Crash")
    url = path(signed.download_url(attach(server, lead), lead))
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "MODE": "client"}
    assert anonymous.get(url).status_code == 404


# --- upload links -------------------------------------------------------------


def test_an_upload_link_attaches_as_the_asker_and_followers_hear(server, lead, dev, anonymous):
    service.create_ticket(user=lead, title="Crash")  # lead reports and follows
    link = server["tickets_upload_link"](dev, ticket="APP-1", filename="shots/login.png")
    assert link["filename"] == "login.png" and link["single_use"] is True
    assert "-F file=@login.png" in link["curl"] and link["url"] in link["curl"]

    response = anonymous.post(path(link["url"]), {"file": SimpleUploadedFile("x.bin", PNG)})
    assert response.status_code == 201, response.content
    attachment = TicketAttachment.objects.get(pk=response.json()["attachment"])
    assert attachment.name == "login.png" and attachment.content_type == "image/png"
    assert attachment.size == len(PNG) and attachment.uploaded_by == people.for_user(dev)
    event = TicketEvent.objects.filter(kind="attachment").get()
    assert event.actor == people.for_user(dev) and event.new == "login.png"
    assert TicketNotification.objects.filter(person=people.for_user(lead), event=event).exists()


def test_an_upload_link_works_once(server, lead, anonymous):
    service.create_ticket(user=lead, title="Crash")
    url = path(server["tickets_upload_link"](lead, ticket="APP-1", filename="a.log")["url"])
    assert anonymous.post(url, {"file": SimpleUploadedFile("a", b"one")}).status_code == 201
    again = anonymous.post(url, {"file": SimpleUploadedFile("a", b"two")})
    assert again.status_code == 410 and "already been used" in again.json()["problems"][0]
    assert TicketAttachment.objects.count() == 1


def test_an_expired_or_tampered_upload_link_is_refused(server, lead, anonymous, monkeypatch):
    service.create_ticket(user=lead, title="Crash")
    old = in_the_past(
        monkeypatch, lambda: server["tickets_upload_link"](lead, ticket="APP-1", filename="a")
    )
    response = anonymous.post(path(old["url"]), {"file": SimpleUploadedFile("a", b"x")})
    assert response.status_code == 410
    url = path(server["tickets_upload_link"](lead, ticket="APP-1", filename="a")["url"])
    bad = url[:-4] + "zz0/"
    assert anonymous.post(bad, {"file": SimpleUploadedFile("a", b"x")}).status_code == 403
    assert TicketAttachment.objects.count() == 0


def test_upload_limits_match_the_board_and_a_refusal_leaves_the_link_usable(
    server, lead, anonymous, settings
):
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "MAX_ATTACHMENT_MB": 1}
    service.create_ticket(user=lead, title="Crash")
    url = path(server["tickets_upload_link"](lead, ticket="APP-1", filename="big.bin")["url"])
    big = SimpleUploadedFile("big.bin", b"x" * (1024 * 1024 + 1))
    response = anonymous.post(url, {"file": big})
    assert response.status_code == 413 and "1 MB" in response.json()["problems"][0]
    assert anonymous.post(url, {}).status_code == 400
    two = [SimpleUploadedFile("a", b"a"), SimpleUploadedFile("b", b"b")]
    assert anonymous.post(url, {"file": two}).status_code == 400
    assert anonymous.get(url).status_code == 405
    assert anonymous.post(url, {"file": SimpleUploadedFile("a", b"ok")}).status_code == 201


def test_outsiders_get_no_upload_link(server, lead, outsider):
    service.create_ticket(user=lead, title="Crash")
    with pytest.raises(PermissionDenied):
        server["tickets_upload_link"](outsider, ticket="APP-1", filename="a.png")


# --- attach: text or base64 ---------------------------------------------------


def test_attach_takes_text(server, lead):
    service.create_ticket(user=lead, title="Crash")
    server["tickets_attach"](lead, ticket="APP-1", filename="notes.md", content_text="# Hé\n")
    attachment = TicketAttachment.objects.get()
    assert attachment.content_type == "text/markdown" and attachment.size == len("# Hé\n".encode())
    with attachment.file.open("rb") as f:
        assert f.read().decode() == "# Hé\n"


def test_attach_needs_exactly_one_of_text_or_base64(server, lead):
    service.create_ticket(user=lead, title="Crash")
    with pytest.raises(service.TicketError, match="exactly one"):
        server["tickets_attach"](lead, ticket="APP-1", filename="a.txt")
    with pytest.raises(service.TicketError, match="exactly one"):
        server["tickets_attach"](
            lead, ticket="APP-1", filename="a.txt", content_text="hi", content_base64="aGk="
        )
    with pytest.raises(service.TicketError, match="empty"):
        server["tickets_attach"](lead, ticket="APP-1", filename="a.txt", content_text="")


def test_attach_text_respects_the_size_limit(server, lead, settings):
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "MAX_ATTACHMENT_MB": 1}
    service.create_ticket(user=lead, title="Crash")
    with pytest.raises(service.TicketError, match="too large"):
        server["tickets_attach"](
            lead, ticket="APP-1", filename="a.log", content_text="x" * (1024 * 1024 + 1)
        )


# --- download: what is shown inline -------------------------------------------


def test_a_preview_is_downscaled_under_the_cap():
    shown = preview_image(png(3000, 2000, noise=True))
    assert shown["mimeType"] == "image/jpeg"
    assert max(shown["width"], shown["height"]) <= IMAGE_SIDE
    assert len(base64.b64decode(shown["data"])) <= IMAGE_BYTES
    with Image.open(io.BytesIO(base64.b64decode(shown["data"]))) as image:
        assert image.format == "JPEG" and image.size == (shown["width"], shown["height"])


def test_a_transparent_image_previews_and_junk_does_not():
    assert preview_image(png(40, 30, mode="RGBA"))["width"] == 40
    assert preview_image(b"not an image") is None


def test_download_carries_the_image_when_the_host_renders_blocks(lead):
    tools = {}
    register_tools(lambda n, d, s, h: tools.__setitem__(n, h), inline_images=True)
    service.create_ticket(user=lead, title="Crash")
    attach(tools, lead, "big.png", png(2400, 1200))
    got = tools["tickets_download"](lead, attachment=str(TicketAttachment.objects.get().pk))
    assert got["image"]["width"] == 1600 and got["url"]
    text, image = content_blocks(got)
    assert text["type"] == "text" and "image" not in json.loads(text["text"])
    assert image == {"type": "image", "data": got["image"]["data"], "mimeType": "image/jpeg"}


def _pdf(lines: list[str]) -> bytes:
    """A one-page PDF whose text layer holds `lines`."""
    stream = "BT /F1 12 Tf 72 720 Td 14 TL " + " ".join(f"({t}) '" for t in lines) + " ET"
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        "/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        f"<< /Length {len(stream)} >>\nstream\n{stream}\nendstream",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    trailer = f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n"
    return out + trailer.encode()


def test_download_extracts_a_pdfs_text_and_says_when_cut(server, lead, monkeypatch):
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead, "report.pdf", _pdf(["Shift report", "All clear"]))
    got = server["tickets_download"](lead, attachment=str(attachment.pk))
    assert "Shift report" in got["text"] and "All clear" in got["text"]
    assert "cut" not in got["content"]

    monkeypatch.setattr("dev_tickets.mcp.PDF_CHARS", 10)
    got = server["tickets_download"](lead, attachment=str(attachment.pk))
    assert len(got["text"]) == 10 and "cut at 10" in got["content"]


def test_download_gives_only_a_link_for_other_files(server, lead):
    service.create_ticket(user=lead, title="Crash")
    attachment = attach(server, lead, "data.zip", b"PK\x03\x04zip", "application/zip")
    got = server["tickets_download"](lead, attachment=str(attachment.pk))
    assert got["url"] and "text" not in got and "image" not in got
    assert got["size"] == 7
