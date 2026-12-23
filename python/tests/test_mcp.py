"""The assistant tools, registered the way a host's MCP server would take them."""

import base64

import pytest
from django.core.exceptions import PermissionDenied

from dev_tickets import people, service
from dev_tickets.mcp import TOOLS, register_tools
from dev_tickets.models import TicketAttachment, TicketNotification
from tests.conftest import PNG

pytestmark = pytest.mark.django_db


@pytest.fixture
def server():
    tools = {}

    def register(name, description, schema, handler):
        assert schema["type"] == "object" and set(schema["required"]) <= set(schema["properties"])
        tools[name] = handler

    names = register_tools(register)
    assert names == [f"tickets_{t.name}" for t in TOOLS]
    return tools


def test_every_tool_is_registered_with_the_prefix(server):
    assert set(server) == {
        "tickets_team", "tickets_list", "tickets_get", "tickets_create", "tickets_update",
        "tickets_comment", "tickets_attach", "tickets_upload_link", "tickets_download",
        "tickets_link", "tickets_unlink",
    }  # fmt: skip


def test_outsiders_get_nothing_from_any_tool(server, outsider, lead):
    ticket = service.create_ticket(user=lead, title="Secret")
    with pytest.raises(PermissionDenied):
        server["tickets_list"](outsider)
    with pytest.raises(PermissionDenied):
        server["tickets_get"](outsider, ticket=ticket.identifier)
    with pytest.raises(PermissionDenied):
        server["tickets_create"](outsider, title="Sneaky")


def test_an_assistant_files_and_updates_like_a_person_and_people_hear(server, lead, dev):
    made = server["tickets_create"](
        dev, title="Clock photo blurry", labels=["Bug"], assignee="Maya Okafor", priority=2
    )
    assert made["ticket"] == "APP-1" and made["reporter"] == "Sam"
    assert made["labels"] == ["Bug"] and made["priority"] == "High"

    updated = server["tickets_update"](dev, ticket="APP-1", state="in_progress", assignee="none")
    assert updated["state"] == "in_progress" and updated["assignee"] is None
    # The assignee was told about the filing and the moves, as with any change.
    assert TicketNotification.objects.filter(person=people.for_user(lead)).count() == 3


def test_refusals_are_worded_for_the_model(server, lead):
    service.create_ticket(user=lead, title="x")
    with pytest.raises(service.TicketError, match="Unknown state"):
        server["tickets_update"](lead, ticket="APP-1", state="nonsense")
    with pytest.raises(service.TicketError, match="Unknown label"):
        server["tickets_create"](lead, title="y", labels=["Nope"])
    with pytest.raises(service.TicketError, match="No ticket"):
        server["tickets_get"](lead, ticket="APP-99")
    with pytest.raises(service.TicketError, match="not linked"):
        service.create_ticket(user=lead, title="z")
        server["tickets_unlink"](lead, ticket="APP-1", other="APP-2")


def test_list_hides_closed_tickets_unless_asked(server, lead):
    service.create_ticket(user=lead, title="Open bug")
    service.create_ticket(user=lead, title="Old bug", state="done")
    assert [t["title"] for t in server["tickets_list"](lead, search="bug")["tickets"]] == [
        "Open bug"
    ]
    everything = server["tickets_list"](lead, search="bug", include_closed=True)
    assert everything["count"] == 2


def test_link_comment_and_unlink_round_trip(server, lead):
    service.create_ticket(user=lead, title="One")
    service.create_ticket(user=lead, title="Two")
    linked = server["tickets_link"](lead, ticket="APP-1", other="APP-2", kind="blocks")
    assert linked["links"] == [
        {"kind": "blocks", "direction": "out", "ticket": "APP-2", "title": "Two"}
    ]
    commented = server["tickets_comment"](lead, ticket="APP-2", body="Waiting on APP-1")
    assert commented["comments"][0]["body"] == "Waiting on APP-1"
    assert server["tickets_unlink"](lead, ticket="APP-2", other="APP-1")["links"] == []
    assert server["tickets_team"](lead)["prefix"] == "APP"


def test_an_assistant_attaches_a_file_and_followers_hear(server, lead, dev):
    service.create_ticket(user=lead, title="Clock photo blurry")
    before = TicketNotification.objects.filter(person=people.for_user(lead)).count()
    shown = server["tickets_attach"](
        dev, ticket="APP-1", filename="shots/clock.png",
        content_base64=base64.b64encode(PNG).decode(),
    )  # fmt: skip
    [listed] = shown["attachments"]
    assert listed["name"] == "clock.png" and listed["uploaded_by"] == "Sam"
    attachment = TicketAttachment.objects.get()
    assert attachment.content_type == "image/png" and attachment.size == len(PNG)
    assert attachment.uploaded_by == people.for_user(dev)
    with attachment.file.open("rb") as f:
        assert f.read() == PNG
    assert TicketNotification.objects.filter(person=people.for_user(lead)).count() == before + 1


def test_attach_refusals_are_worded_for_the_model(server, lead, settings):
    service.create_ticket(user=lead, title="x")
    with pytest.raises(service.TicketError, match="not valid base64"):
        server["tickets_attach"](lead, ticket="APP-1", filename="a.txt", content_base64="%%%")
    with pytest.raises(service.TicketError, match="empty"):
        server["tickets_attach"](lead, ticket="APP-1", filename="a.txt", content_base64="")
    with pytest.raises(service.TicketError, match="filename"):
        server["tickets_attach"](lead, ticket="APP-1", filename=" ", content_base64="aGk=")
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "MAX_ATTACHMENT_MB": 1}
    big = base64.b64encode(b"x" * (1024 * 1024 + 1)).decode()
    with pytest.raises(service.TicketError, match="too large"):
        server["tickets_attach"](lead, ticket="APP-1", filename="a.bin", content_base64=big)
    assert not TicketAttachment.objects.exists()


def test_outsiders_cannot_attach(server, outsider, lead):
    service.create_ticket(user=lead, title="Secret")
    with pytest.raises(PermissionDenied):
        server["tickets_attach"](outsider, ticket="APP-1", filename="a.txt", content_base64="aGk=")


def test_an_assistant_downloads_what_tickets_get_lists(server, lead):
    service.create_ticket(user=lead, title="Crash")
    server["tickets_attach"](
        lead, ticket="APP-1", filename="clock.png", content_base64=base64.b64encode(PNG).decode()
    )
    server["tickets_attach"](
        lead, ticket="APP-1", filename="trace.log",
        content_base64=base64.b64encode("Traceback é\n".encode()).decode(),
        content_type="text/plain",
    )  # fmt: skip
    image, log = server["tickets_get"](lead, ticket="APP-1")["attachments"]

    got = server["tickets_download"](lead, attachment=image["id"])
    assert got["ticket"] == "APP-1" and got["content_type"] == "image/png"
    assert got["url"].startswith("https://app.example.com/devtickets-files/signed/download/")
    # Registered without inline_images: the link only, never base64 as text.
    assert "image" not in got and "text" not in got and "content_base64" not in got

    got = server["tickets_download"](lead, attachment=log["id"])
    assert got["text"] == "Traceback é\n" and got["url"]


def test_download_refusals(server, lead, outsider):
    service.create_ticket(user=lead, title="Secret")
    server["tickets_attach"](lead, ticket="APP-1", filename="a.txt", content_base64="aGk=")
    attachment = server["tickets_get"](lead, ticket="APP-1")["attachments"][0]["id"]
    with pytest.raises(PermissionDenied):
        server["tickets_download"](outsider, attachment=attachment)
    with pytest.raises(service.TicketError, match="No attachment"):
        server["tickets_download"](lead, attachment="999")
    with pytest.raises(service.TicketError, match="No attachment"):
        server["tickets_download"](lead, attachment="nope")
