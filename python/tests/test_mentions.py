"""@mentions: a team member named in a description or comment is told, and follows."""

from datetime import timedelta

import pytest
from django.utils import timezone

from dev_tickets import mentions, notify, people, service, titles
from dev_tickets.models import TicketNotification, TicketSubscription
from tests.conftest import browser, gql

pytestmark = pytest.mark.django_db


def at(user) -> str:
    person = people.for_user(user)
    return f"@[{person.display_name}](mention:{person.pk})"


def rows(user) -> list[TicketNotification]:
    return list(
        TicketNotification.objects.filter(person=people.for_user(user), read_at__isnull=True)
        .select_related("event__actor")
        .order_by("pk")
    )


def lines(user) -> list[str]:
    return [notify.summary(n.event, n.mentioned) for n in rows(user)]


def follows(ticket, user) -> bool:
    return TicketSubscription.objects.filter(ticket=ticket, person=people.for_user(user)).exists()


def later():
    return timezone.now() + notify.email_after() + timedelta(seconds=1)


def test_a_mention_in_a_comment_tells_and_subscribes_the_person(lead, dev):
    ticket = service.create_ticket(user=lead, title="Totals")
    assert not follows(ticket, dev)

    service.add_comment(ticket, lead, f"{at(dev)} can you look at the totals?")

    assert follows(ticket, dev)
    assert lines(dev) == ["Maya Okafor mentioned you: @Sam can you look at the totals?"]
    # Following now, so the next change reaches them as an ordinary one.
    service.add_comment(ticket, lead, "Never mind, found it")
    assert lines(dev)[-1] == "Maya Okafor commented: Never mind, found it"


def test_a_mention_in_a_new_ticket_and_in_an_edited_description(lead, dev):
    ticket = service.create_ticket(user=lead, title="Export", description=f"For {at(dev)}")
    assert lines(dev) == ["Maya Okafor mentioned you in a new ticket"]
    notify.mark_read(dev)

    # Editing the description again does not repeat the mention...
    service.update_ticket(ticket, lead, description=f"For {at(dev)}, today")
    assert lines(dev) == ["Maya Okafor edited the description"]
    notify.mark_read(dev)
    notify.mark_read(lead)

    # ...but someone newly mentioned is told.
    service.update_ticket(ticket, dev, description=f"For {at(dev)} and {at(lead)}")
    assert lines(lead) == ["Sam mentioned you in the description"]


def test_an_edit_tells_only_whom_it_newly_mentions(lead, dev):
    ticket = service.create_ticket(user=lead, title="Totals")
    comment = service.add_comment(ticket, lead, "Looks wrong")
    assert rows(dev) == []

    service.edit_comment(comment.pk, lead, f"Looks wrong, {at(dev)}?")
    [row] = rows(dev)
    assert row.mentioned and row.event.comment_id == comment.pk
    notify.mark_read(dev)

    service.edit_comment(comment.pk, lead, f"Looks wrong, {at(dev)}? Thanks")
    assert rows(dev) == []


def test_mentions_that_tell_nobody(lead, dev, outsider):
    ticket = service.create_ticket(user=lead, title="Totals")
    service.subscribe(ticket, dev)
    # Yourself, someone off the team, an unknown id, and an example in code.
    service.add_comment(
        ticket, lead,
        f"{at(lead)} {at(outsider)} @[Ghost](mention:999) `{at(dev)}`\n\n```\n{at(dev)}\n```",
    )  # fmt: skip
    assert not follows(ticket, outsider)
    assert TicketNotification.objects.filter(mentioned=True).count() == 0
    # dev still hears of the comment as a follower, not as mentioned.
    assert [n.mentioned for n in rows(dev)] == [False]


def test_the_bell_and_the_email_say_mentioned_you(lead, dev, mailoutbox):
    ticket = service.create_ticket(user=lead, title="Totals")
    service.add_comment(ticket, lead, f"**Over to** {at(dev)}")

    feed = gql(browser(dev), "{ devTickets { notifications { summary } } }")
    assert feed["data"]["devTickets"]["notifications"][0]["summary"] == (
        "Maya Okafor mentioned you: **Over to** @Sam"
    )
    assert notify.deliver(now=later()) == 1
    msg = mailoutbox[0]
    assert "Maya Okafor mentioned you" in msg.body and "@Sam" in msg.body
    assert "mention:" not in msg.body
    html = msg.alternatives[0][0]
    assert "<strong>Over to</strong> @Sam" in html and "mention:" not in html


def test_plain_and_ids():
    text = "Hi @[Maya Okafor](mention:12) and @[Sam](mention:7); `@[Not](mention:3)`"
    assert mentions.ids(text) == {12, 7}
    assert mentions.plain(text) == "Hi @Maya Okafor and @Sam; `@Not`"


def test_a_title_written_from_the_description_reads_the_mention_as_a_name(settings):
    assert titles.title_for("Totals off, @[Sam](mention:7) please check") == (
        "Totals off, @Sam please check"
    )
    seen = []
    settings.DEV_TICKETS = {
        **settings.DEV_TICKETS,
        "TITLE_GENERATOR": lambda text, request: seen.append(text) or "Totals",
    }
    assert titles.title_for("For @[Sam](mention:7)") == "Totals" and seen == ["For @Sam"]
