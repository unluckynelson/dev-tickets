"""The "Create ticket" shortcut: who Slack's requests may file as, and what is filed."""

import hashlib
import hmac
import json
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from django.contrib.auth import get_user_model
from django.test import Client

from dev_tickets import chat, people, slack_inbound
from dev_tickets.models import (
    ChatDelivery,
    ChatDestination,
    ChatThread,
    DevTicket,
    SlackSource,
    TicketLabel,
    TrackerSettings,
)
from tests.conftest import browser, csrf_header

pytestmark = pytest.mark.django_db

URL = "/devtickets/slack/interactions/"
TOKEN = "xoxb-not-a-real-token-mnop"
SECRET = "8f742231b10e8888abcd99yyyzzz85a5"
TS = "1700000000.000100"


class FakeSlack:
    """Slack's side: who its users are, and every call it was sent."""

    def __init__(self):
        self.calls = []
        self.down = set()
        self.users = {
            "U1": {"profile": {"email": "Lead@Example.com", "display_name": "maya"}},
            "U2": {"profile": {"email": "out@example.com"}},
            "U3": {"real_name": "Tom Nakamura", "profile": {"email": "tom@client.example"}},
        }

    def __call__(self, method, url, body, headers, timeout):
        name = urlsplit(url).path.rsplit("/", 1)[-1]
        payload = json.loads(body) if body else None
        self.calls.append((name, payload))
        if name in self.down:
            raise OSError("timed out")
        answer = {"ok": True, "ts": "1700000009.000001"}
        if name == "users.info":
            user = self.users.get(parse_qs(urlsplit(url).query)["user"][0])
            answer = {"ok": True, "user": user} if user else {"ok": False, "error": "not_found"}
        return 200, {}, json.dumps(answer).encode()

    def sent(self, name):
        return [payload for called, payload in self.calls if called == name]

    @property
    def view(self):
        [opened] = self.sent("views.open")
        return opened["view"]


@pytest.fixture
def fake(monkeypatch):
    fake = FakeSlack()
    monkeypatch.setattr(chat, "transport", fake)
    monkeypatch.setattr(chat, "run_in_background", lambda target: target())
    TrackerSettings.objects.create(slack_token=TOKEN, slack_signing_secret=SECRET)
    return fake


def post(payload, *, secret=SECRET, age=0, tamper=b""):
    body = urlencode({"payload": json.dumps(payload)}).encode()
    stamp = str(int(time.time()) - age)
    digest = hmac.new(secret.encode(), f"v0:{stamp}:".encode() + body, hashlib.sha256).hexdigest()
    return Client(enforce_csrf_checks=True).post(
        URL, data=body + tamper, content_type="application/x-www-form-urlencoded",
        headers={"X-Slack-Request-Timestamp": stamp, "X-Slack-Signature": f"v0={digest}"},
    )  # fmt: skip


def picked(text="Export drops the *totals* row", user="U1", channel="C1", **message):
    return {
        "type": "message_action", "callback_id": "create_ticket", "trigger_id": "T.1",
        "team": {"id": "T1", "domain": "acme"}, "user": {"id": user}, "message_ts": TS,
        "channel": {"id": channel, "name": "eng-bugs"},
        "message": {"ts": TS, "user": "U3", "text": text, **message},
    }  # fmt: skip


def submitted(view, user="U1", view_id="V1", **answers):
    """The form sent back as it was opened, with `answers` typed over it."""
    values = {}
    for block in view["blocks"]:
        if block["type"] != "input":
            continue
        key, element = block["block_id"], block["element"]
        if element["type"] == "plain_text_input":
            field = {"value": answers.get(key, element.get("initial_value"))}
        elif element["type"] == "multi_static_select":
            field = {"selected_options": [{"value": v} for v in answers.get(key, [])]}
        else:
            value = answers.get(key, element.get("initial_option", {}).get("value"))
            field = {"selected_option": {"value": value} if value else None}
        values[key] = {key: {"type": element["type"], **field}}
    return {
        "type": "view_submission", "user": {"id": user},
        "view": {"id": view_id, "callback_id": view["callback_id"],
                 "private_metadata": view["private_metadata"], "state": {"values": values}},
    }  # fmt: skip


def blocks(view):
    return {b["block_id"]: b["element"] for b in view["blocks"] if b["type"] == "input"}


# --- is it Slack? -----------------------------------------------------------------


def test_only_a_fresh_request_signed_with_the_secret_is_answered(lead, fake):
    assert post(picked(), secret="another-secret").status_code == 401
    assert post(picked(), tamper=b"&x=1").status_code == 401
    assert post(picked(), age=600).status_code == 401
    assert post(picked(), age=-600).status_code == 401
    assert Client().post(URL, {"payload": "{}"}).status_code == 401
    assert fake.calls == []
    assert post(picked()).status_code == 200


def test_the_address_does_not_exist_until_set_up_or_on_a_client(lead, fake, settings):
    settings.DEV_TICKETS = {
        **settings.DEV_TICKETS, "MODE": "client", "HUB_URL": "https://hub.example.com",
        "HUB_API_KEY": "dt_x", "SOURCE": "staging",
    }  # fmt: skip
    assert post(picked()).status_code == 404
    settings.DEV_TICKETS = {"MODE": "standalone"}
    TrackerSettings.objects.update(slack_signing_secret="")
    slack_inbound.conf.clear_cache()
    assert post(picked(), secret="").status_code == 404


def test_other_interactions_are_acknowledged_and_ignored(lead, fake):
    assert post({"type": "block_actions"}).status_code == 200
    other = {"type": "view_submission", "user": {"id": "U1"}, "view": {"callback_id": "else"}}
    assert post(other).status_code == 200
    assert fake.calls == []


# --- who is it? -------------------------------------------------------------------


def test_a_workspace_member_without_access_is_refused_both_times(lead, outsider, fake):
    post(picked(user="U2"))
    assert "does not have access" in fake.view["blocks"][0]["text"]["text"]
    assert "callback_id" not in fake.view

    fake.calls.clear()
    post(picked())
    answer = post(submitted(fake.view, user="U2")).json()
    assert answer["view"]["title"]["text"] == "Not filed"
    assert not DevTicket.objects.exists()


def test_a_client_team_member_may_file_on_a_hub_only(fake, settings):
    tom = people.for_remote("tom@client.example", "Tom", team=True)
    with pytest.raises(slack_inbound.Refused):
        slack_inbound.person_for(tom.email)
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "MODE": "hub"}
    assert slack_inbound.person_for(tom.email) == tom
    people.for_remote("tom@client.example", "Tom", team=False)
    with pytest.raises(slack_inbound.Refused):
        slack_inbound.person_for(tom.email)


def test_a_deactivated_local_user_is_not_let_in_as_a_remote_person(dev, settings):
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "MODE": "hub"}
    people.for_remote(dev.email, "Sam", team=True)
    get_user_model().objects.filter(pk=dev.pk).update(is_active=False)
    with pytest.raises(slack_inbound.Refused):
        slack_inbound.person_for(dev.email)


@pytest.mark.parametrize(
    "user",
    [
        {"profile": {}},
        {"deleted": True, "profile": {"email": "lead@example.com"}},
        {"is_email_confirmed": False, "profile": {"email": "lead@example.com"}},
    ],
)
def test_an_address_slack_does_not_vouch_for_is_refused(lead, fake, user):
    fake.users["U1"] = user
    post(picked())
    assert fake.view["title"]["text"] == "Not filed"


# --- the form ---------------------------------------------------------------------


def test_the_form_is_filled_in_from_the_message(lead, dev, fake):
    post(picked("Export drops the *totals* row\nsee <https://x.example/a?b=1&amp;c=2|the report>"))
    fields = blocks(fake.view)
    assert fields["title"]["initial_value"] == "Export drops the totals row"
    assert "[the report](https://x.example/a?b=1&c=2)" in fields["description"]["initial_value"]
    assert fields["priority"]["initial_option"]["value"] == "3"
    # DEFAULT_ASSIGNEE, as when filing from the widget.
    assert fields["assignee"]["initial_option"]["text"]["text"] == "Maya Okafor"


def test_a_message_without_words_still_opens_the_form(lead, fake):
    TicketLabel.objects.all().delete()  # Slack refuses a select with no options
    post(picked("", files=[{"id": "F1"}]))
    fields = blocks(fake.view)
    assert "initial_value" not in fields["title"] and "labels" not in fields
    assert "files stay in Slack" in json.dumps(fake.view)


def test_a_long_message_is_cut_to_what_slack_accepts(lead, fake):
    post(picked("word " * 2000))
    assert len(blocks(fake.view)["description"]["initial_value"]) == 3000


def test_slack_hears_about_a_form_that_could_not_be_opened(lead, fake):
    fake.down = {"views.open"}
    assert post(picked()).status_code == 502


def test_mrkdwn_becomes_markdown():
    def md(text):
        return slack_inbound.markdown(text, {"U3": "Tom"})

    assert md("*bold* ~gone~ _soft_ 2*3*4") == "**bold** ~~gone~~ _soft_ 2*3*4"
    assert md("<@U3> <@U9> <@U8|sam> <!here> <#C1|bugs> <!subteam^S1|@eng>") == (
        "@Tom @someone @sam @here #bugs @eng"
    )
    assert md("<https://a.example> <mailto:a@b.example|a@b.example>") == (
        "https://a.example a@b.example"
    )
    assert md("a &lt;b&gt; &amp;amp; c") == "a <b> &amp; c"
    assert md("`*not bold*` ```x = *y*```") == "`*not bold*` \n```\nx = *y*\n```"
    assert md("• one\n• two") == "- one\n- two"


# --- filing -----------------------------------------------------------------------


def test_submitting_files_the_ticket_as_the_person_who_clicked(
    lead, dev, fake, django_capture_on_commit_callbacks
):
    post(picked(thread_ts="1699999999.000001"))
    label = TicketLabel.objects.first()
    sam = people.for_user(dev)
    with django_capture_on_commit_callbacks(execute=True):
        answer = post(submitted(
            fake.view, title="Totals missing", priority="1", assignee=str(sam.pk),
            labels=[str(label.pk)],
        )).json()  # fmt: skip
    ticket = DevTicket.objects.get()
    assert (ticket.title, ticket.priority, ticket.assignee) == ("Totals missing", 1, sam)
    assert ticket.reported_by == people.for_user(lead)
    assert list(ticket.labels.all()) == [label]
    assert (ticket.source, ticket.context_label) == ("Slack", "#eng-bugs")
    assert ticket.page_url == (
        "https://acme.slack.com/archives/C1/p1700000000000100"
        "?thread_ts=1699999999.000001&cid=C1"
    )
    assert answer["response_action"] == "update"
    assert f"/{ticket.identifier}|{ticket.identifier}>" in json.dumps(answer)
    # Not a destination: one reply, in the thread the message is in.
    [reply] = fake.sent("chat.postMessage")
    assert (reply["channel"], reply["thread_ts"]) == ("C1", "1699999999.000001")


def test_the_same_form_sent_twice_files_one_ticket(lead, fake):
    post(picked())
    form = submitted(fake.view)
    first, second = post(form).json(), post(form).json()
    assert first == second and DevTicket.objects.count() == 1


def test_a_message_filed_before_says_so(lead, fake):
    post(picked())
    post(submitted(fake.view))
    fake.calls.clear()
    post(picked())
    assert "Already filed" in json.dumps(fake.view)
    post(submitted(fake.view, view_id="V2"))
    assert DevTicket.objects.count() == SlackSource.objects.count() == 2


def test_a_mistake_keeps_the_form_open(lead, fake):
    post(picked())
    answer = post(submitted(fake.view, title="   ")).json()
    assert answer == {"response_action": "errors", "errors": {"title": "A ticket needs a title."}}
    fake.down = {"users.info"}
    assert post(submitted(fake.view)).json()["response_action"] == "errors"
    assert not DevTicket.objects.exists()


@pytest.mark.parametrize("events", [["created"], []])
def test_in_a_destination_the_message_is_the_tickets_thread(
    lead, fake, django_capture_on_commit_callbacks, events
):
    dest = ChatDestination.objects.create(
        kind="slack", name="#eng-bugs", slack_channel_id="C1", events=[*events, "comment"]
    )
    post(picked())
    with django_capture_on_commit_callbacks(execute=True):
        post(submitted(fake.view))
    ticket = DevTicket.objects.get()
    # One confirmation, naming the ticket, even where new tickets are not posted.
    [reply] = fake.sent("chat.postMessage")
    assert reply["thread_ts"] == TS and ticket.identifier in json.dumps(reply["blocks"])
    assert ChatThread.objects.get(destination=dest, ticket=ticket).ts == TS
    assert not ChatDelivery.objects.exists()

    with django_capture_on_commit_callbacks(execute=True):
        slack_inbound.service.add_comment(ticket, lead, "On it")
    assert fake.sent("chat.postMessage")[-1]["thread_ts"] == TS


# --- Settings ---------------------------------------------------------------------


def save(client, **data):
    return client.post(
        "/devtickets/settings/chat/slack/shortcut/", data=json.dumps(data),
        content_type="application/json", headers=csrf_header(client),
    )  # fmt: skip


def test_the_signing_secret_is_saved_and_never_shown(lead, fake, settings):
    TrackerSettings.objects.update(slack_signing_secret="")
    client = browser(lead)
    assert save(client, signingSecret=TOKEN).status_code == 400
    answer = save(client, signingSecret=SECRET)
    assert answer.json()["slack"]["shortcut"] == {"hasSecret": True, "locked": False}
    assert SECRET not in answer.content.decode()
    assert save(client, off=True).json()["slack"]["shortcut"]["hasSecret"] is False

    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "SLACK_SIGNING_SECRET": SECRET}
    assert save(client, off=True).status_code == 400


def test_only_someone_who_may_configure_sets_the_secret(outsider, fake):
    assert save(browser(outsider), signingSecret=SECRET).status_code == 403
