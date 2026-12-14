"""Ticket changes posted to Slack and Discord: what is posted, where, and when it is not."""

import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from django.core.management import call_command
from django.utils import timezone

from dev_tickets import chat, service, states
from dev_tickets.models import ChatDelivery, ChatDestination, ChatThread, TrackerSettings
from tests.conftest import browser, csrf_header

pytestmark = pytest.mark.django_db

TOKEN = "xoxb-not-a-real-token-mnop"
HOOK = "https://discord.com/api/webhooks/123456/secret-token_AbCd"


class FakeChat:
    """Answers for Slack and Discord, keeping every request it was sent."""

    def __init__(self):
        self.sent = []
        self.slack_error = ""
        self.discord_status = 200
        self.throttle = False
        self.ts = 0

    def __call__(self, method, url, body, headers, timeout):
        payload = json.loads(body) if body else None
        self.sent.append({"method": method, "url": url, "payload": payload, "headers": headers})
        if self.throttle:
            return 429, {"retry-after": "30"}, b'{"ok": false, "error": "ratelimited"}'
        if url.startswith(chat.SLACK_API):
            return self._slack(url, payload)
        if method == "GET":
            return 200, {}, json.dumps({"name": "Ticket bot", "channel_id": "9"}).encode()
        return self.discord_status, {}, b'{"id": "1"}'

    def _slack(self, url, payload):
        method = urlsplit(url).path.rsplit("/", 1)[-1]
        if self.slack_error:
            return 200, {}, json.dumps({"ok": False, "error": self.slack_error}).encode()
        if method == "auth.test":
            return 200, {}, b'{"ok": true, "team": "Acme", "user": "tickets"}'
        if method == "conversations.list":
            cursor = parse_qs(urlsplit(url).query).get("cursor", [""])[0]
            if not cursor:
                page = [{"id": "C1", "name": "eng-bugs", "is_member": True}]
                return 200, {}, json.dumps({
                    "ok": True, "channels": page, "response_metadata": {"next_cursor": "p2"},
                }).encode()  # fmt: skip
            page = [{"id": "C2", "name": "secret", "is_private": True, "is_member": False}]
            return 200, {}, json.dumps({"ok": True, "channels": page}).encode()
        self.ts += 1
        return 200, {}, json.dumps({"ok": True, "ts": f"1700000000.{self.ts:06d}"}).encode()

    def posts(self, kind=None):
        rows = [r for r in self.sent if r["method"] == "POST" and "auth.test" not in r["url"]]
        if kind == "slack":
            return [r for r in rows if r["url"].startswith(chat.SLACK_API)]
        if kind == "discord":
            return [r for r in rows if "discord" in r["url"]]
        return rows


@pytest.fixture
def fake(monkeypatch):
    fake = FakeChat()
    monkeypatch.setattr(chat, "transport", fake)
    monkeypatch.setattr(chat, "run_in_background", lambda target: target())
    chat._channels.clear()
    return fake


@pytest.fixture
def slack(db):
    TrackerSettings.objects.create(slack_token=TOKEN, slack_workspace="Acme")
    return ChatDestination.objects.create(
        kind="slack", name="#eng-bugs", slack_channel_id="C1", events=list(chat.DEFAULT_TOPICS)
    )


@pytest.fixture
def discord(db):
    return ChatDestination.objects.create(
        kind="discord", name="Bugs", discord_url=HOOK, events=list(chat.DEFAULT_TOPICS)
    )


def file(user, title="Export drops the totals row", **kw):
    return service.create_ticket(user=user, title=title, **kw)


# --- posting ----------------------------------------------------------------------


def test_a_new_ticket_is_posted_after_the_save_commits(
    lead, slack, fake, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        ticket = file(lead)
    [post] = fake.posts("slack")
    assert post["payload"]["channel"] == "C1"
    head = post["payload"]["blocks"][0]["text"]["text"]
    assert (
        f"<https://app.example.com/admin/dev-tickets/{ticket.identifier}|{ticket.identifier}>"
        in head
    )
    assert "Maya Okafor reported it" in head
    assert ChatThread.objects.get(destination=slack, ticket=ticket).ts
    assert not ChatDelivery.objects.exists()


def test_nothing_is_posted_for_a_change_that_rolls_back(lead, slack, fake):
    from django.db import transaction

    with pytest.raises(RuntimeError), transaction.atomic():
        file(lead)
        raise RuntimeError
    assert not ChatDelivery.objects.exists()
    assert chat.send_due() == 0 and fake.posts() == []


def test_later_changes_reply_in_the_ticket_thread_and_a_close_shows_in_the_channel(
    lead, slack, fake, django_capture_on_commit_callbacks
):
    with django_capture_on_commit_callbacks(execute=True):
        ticket = file(lead)
    with django_capture_on_commit_callbacks(execute=True):
        service.update_ticket(ticket, lead, state=states.DONE)
    parent, reply = fake.posts("slack")
    thread = ChatThread.objects.get(ticket=ticket)
    assert reply["payload"]["thread_ts"] == thread.ts
    assert reply["payload"]["reply_broadcast"] is True
    assert "moved it to Done" in reply["payload"]["blocks"][0]["text"]["text"]


def test_one_save_with_several_changes_is_one_message(
    lead, dev, slack, fake, django_capture_on_commit_callbacks
):
    slack.events = ["moved", "assigned"]
    slack.save()
    ticket = file(lead)
    with django_capture_on_commit_callbacks(execute=True):
        service.update_ticket(ticket, lead, state=states.IN_PROGRESS, assignee=dev)
    [post] = fake.posts("slack")
    text = post["payload"]["blocks"][0]["text"]["text"]
    assert "moved it to In Progress" in text and "assigned it to Sam" in text


def test_only_the_topics_and_lanes_a_destination_asked_for_are_posted(lead, slack, fake):
    slack.events, slack.lanes = ["moved"], [states.IN_PROGRESS]
    slack.save()
    ticket = file(lead)
    service.update_ticket(ticket, lead, priority=1)
    service.update_ticket(ticket, lead, state=states.TODO)
    assert not ChatDelivery.objects.exists()
    service.update_ticket(ticket, lead, state=states.IN_PROGRESS)
    assert ChatDelivery.objects.get().topic == "moved"


def test_a_disabled_destination_gets_nothing(lead, slack, fake):
    slack.enabled = False
    slack.save()
    file(lead)
    assert not ChatDelivery.objects.exists()


def test_ticket_text_goes_out_only_when_the_destination_includes_it(lead, discord, fake):
    ticket = file(lead, description="Customer Acme's payroll export is wrong")
    service.add_comment(ticket, lead, "Their salary file shows it")
    chat.send_due()
    embed = fake.posts("discord")[0]["payload"]["embeds"][0]
    assert "payroll" not in embed["description"] and "salary" not in embed["description"]
    assert "Maya Okafor commented" in embed["description"]

    discord.include_text = True
    discord.save()
    ticket = file(lead, description="Customer Acme's payroll export is wrong")
    chat.send_due()
    embed = fake.posts("discord")[-1]["payload"]["embeds"][0]
    assert "payroll" in embed["description"]


def test_typed_text_cannot_ping_a_channel(lead, slack, discord, fake):
    file(lead, title="<!channel> @everyone look <https://evil.example|here>")
    chat.send_due()
    slack_text = json.dumps(fake.posts("slack")[0]["payload"])
    assert "<!channel>" not in slack_text and "&lt;!channel&gt;" in slack_text
    assert "<https://evil.example" not in slack_text
    discord_post = fake.posts("discord")[0]["payload"]
    assert discord_post["allowed_mentions"] == {"parse": []}


def test_a_failure_is_retried_later_then_given_up(lead, discord, fake):
    fake.discord_status = 500
    file(lead)
    now = timezone.now()
    assert chat.send_due(now) == 0
    row = ChatDelivery.objects.get()
    assert row.attempts == 1 and row.next_attempt_at > now
    discord.refresh_from_db()
    assert "500" in discord.last_error and HOOK not in discord.last_error

    for step in chat.BACKOFF:
        now += step + timedelta(seconds=1)
        chat.send_due(now)
    assert not ChatDelivery.objects.exists()


def test_a_throttled_service_is_left_alone_for_as_long_as_it_asks(lead, slack, fake):
    fake.throttle = True
    file(lead)
    now = timezone.now()
    chat.send_due(now)
    row = ChatDelivery.objects.get()
    assert row.next_attempt_at >= now + timedelta(seconds=30)


def test_stale_changes_are_dropped_instead_of_flooding_a_mended_channel(lead, slack, fake):
    file(lead)
    later = timezone.now() + chat.STALE_AFTER + timedelta(minutes=1)
    assert chat.send_due(later) == 0
    assert fake.posts() == [] and not ChatDelivery.objects.exists()


def test_a_destination_held_by_another_run_is_skipped(lead, slack, fake):
    file(lead)
    ChatDestination.objects.filter(pk=slack.pk).update(
        sending_until=timezone.now() + timedelta(minutes=1)
    )
    assert chat.send_due() == 0 and ChatDelivery.objects.count() == 1


def test_the_cron_command_posts_what_is_due(lead, slack, fake):
    file(lead)
    call_command("devtickets_notify")
    assert len(fake.posts("slack")) == 1


def test_a_client_install_never_posts(lead, slack, fake, settings):
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "MODE": "client", "HUB_URL": "https://hub",
                            "HUB_API_KEY": "dt_x", "SOURCE": "laptop"}  # fmt: skip
    assert chat.send_due() == 0


def test_without_inline_sending_the_cron_run_posts_it(
    lead, slack, fake, settings, django_capture_on_commit_callbacks
):
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "CHAT_SEND_INLINE": False}
    with django_capture_on_commit_callbacks(execute=True) as callbacks:
        file(lead)
    assert callbacks == [] and fake.posts() == []
    assert chat.send_due() == 1


# --- settings ---------------------------------------------------------------------


def settings_post(client, path, body):
    return client.post(
        f"/devtickets/settings/chat/{path}", data=json.dumps(body),
        content_type="application/json", headers=csrf_header(client),
    )  # fmt: skip


def test_a_slack_token_is_tried_before_it_is_saved_and_never_shown_again(lead, fake):
    client = browser(lead)
    fake.slack_error = "invalid_auth"
    refused = settings_post(client, "slack/", {"token": TOKEN})
    assert refused.status_code == 400 and "does not accept" in refused.json()["message"]
    assert not TrackerSettings.objects.filter(slack_token=TOKEN).exists()

    fake.slack_error = ""
    state = settings_post(client, "slack/", {"token": TOKEN}).json()
    assert state["slack"]["workspace"] == "Acme" and state["slack"]["hasToken"]
    assert TOKEN not in json.dumps(state)


def test_channels_are_listed_across_pages_and_filtered(lead, slack, fake):
    client = browser(lead)
    rows = client.get("/devtickets/settings/chat/slack/channels/?q=sec").json()["channels"]
    assert rows == [{"id": "C2", "name": "secret", "private": True, "member": False}]
    client.get("/devtickets/settings/chat/slack/channels/")
    assert sum("conversations.list" in r["url"] for r in fake.sent) == 2  # cached


def test_adding_a_slack_channel_needs_one_slack_lists(lead, fake):
    TrackerSettings.objects.create(slack_token=TOKEN)
    client = browser(lead)
    assert (
        settings_post(client, "destinations/", {"kind": "slack", "channelId": "C9"}).status_code
        == 400
    )
    state = settings_post(client, "destinations/", {"kind": "slack", "channelId": "C1"}).json()
    [dest] = state["destinations"]
    assert dest["name"] == "#eng-bugs" and dest["events"] == chat.DEFAULT_TOPICS


def test_a_discord_webhook_must_be_discords_own(lead, fake):
    client = browser(lead)
    for url in ("https://evil.example/api/webhooks/1/x", "http://discord.com/api/webhooks/1/x"):
        assert (
            settings_post(client, "destinations/", {"kind": "discord", "url": url}).status_code
            == 400
        )
    assert fake.sent == []
    state = settings_post(client, "destinations/", {"kind": "discord", "url": HOOK}).json()
    [dest] = state["destinations"]
    assert dest["name"] == "Ticket bot" and HOOK not in json.dumps(state)
    assert dest["urlHint"].endswith("AbCd")


def test_a_destination_is_changed_tested_and_removed(lead, discord, fake):
    client = browser(lead)
    path = f"destinations/{discord.pk}/"
    bad = settings_post(client, path, {"events": ["everything"]})
    assert bad.status_code == 400
    state = settings_post(
        client, path, {"events": ["moved"], "lanes": ["done"], "includeText": True}
    ).json()
    assert state["destinations"][0]["lanes"] == ["done"]
    tested = settings_post(client, f"{path}test/", {}).json()
    assert tested["ok"] and fake.posts("discord")
    assert settings_post(client, path, {"delete": True}).json()["destinations"] == []


def test_only_someone_who_may_configure_reaches_it(dev, outsider, settings, fake):
    assert browser(outsider).get("/devtickets/settings/chat/").status_code == 403
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "CAN_CONFIGURE": lambda u: u.username == "x"}
    assert browser(dev).get("/devtickets/settings/chat/").status_code == 403


def test_a_client_is_told_to_set_it_up_on_the_hub(lead, fake, settings):
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "MODE": "client", "HUB_URL": "https://hub",
                            "HUB_API_KEY": "dt_x", "SOURCE": "laptop"}  # fmt: skip
    client = browser(lead)
    assert client.get("/devtickets/settings/chat/").json()["client"] is True
    refused = settings_post(client, "destinations/", {"kind": "discord", "url": HOOK})
    assert refused.status_code == 400 and "hub" in refused.json()["message"]
