"""Settings → AI: a model behind any OpenAI-compatible endpoint writes ticket titles."""

import json

import pytest

from dev_tickets import ai, conf, titles
from dev_tickets.models import TrackerSettings
from tests.conftest import browser
from tests.test_settings import post

pytestmark = pytest.mark.django_db


class Provider:
    """Answers for the AI provider and remembers what it was sent."""

    def __init__(self, status=200, answer="Totals row missing from Excel export", raw=None):
        self.status, self.answer, self.raw, self.calls = status, answer, raw, []

    def __call__(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": json.loads(body), "headers": headers})
        if isinstance(self.status, Exception):
            raise self.status
        raw = self.raw
        if raw is None:
            raw = json.dumps({"choices": [{"message": {"content": self.answer}}]}).encode()
        return self.status, raw


@pytest.fixture
def provider(monkeypatch):
    fake = Provider()
    monkeypatch.setattr(ai, "transport", fake)
    return fake


SETUP = {"endpoint": "https://api.example.com/v1", "apiKey": "sk-test-1234567890abcd",
         "model": "small-model"}  # fmt: skip


def test_saved_after_a_test_title_and_then_writes_titles(lead, provider):
    c = browser(lead)
    assert post(c, "ai/test/", SETUP).json() == {
        "ok": True, "message": "", "title": "Totals row missing from Excel export"
    }
    state = post(c, "ai/", SETUP).json()
    assert state["enabled"] and state["model"] == "small-model"
    # The key is never sent back, only enough to recognise it.
    assert state["hasKey"] and state["keyHint"] == "sk-tes" and "apiKey" not in state
    assert TrackerSettings.load().ai_api_key == SETUP["apiKey"]

    call = provider.calls[-1]
    assert call["url"] == "https://api.example.com/v1/chat/completions"
    assert call["headers"]["Authorization"] == "Bearer sk-test-1234567890abcd"
    assert call["body"]["model"] == "small-model"

    provider.answer = '"Clock-in photo is blurry."\nHope that helps!'
    assert titles.title_for("The photo at clock-in is blurry") == "Clock-in photo is blurry"
    # Mentions reach the model as names.
    titles.title_for("Ask @[Sam Rivera](mention:2)")
    assert provider.calls[-1]["body"]["messages"][1]["content"] == "Ask @Sam Rivera"


def test_a_failing_setup_is_not_saved_and_says_why(lead, provider):
    c = browser(lead)
    provider.status, provider.raw = 401, json.dumps({"error": {"message": "Bad key"}}).encode()
    refused = post(c, "ai/", SETUP)
    assert refused.status_code == 400
    assert refused.json()["message"] == "Not saved: The AI provider answered 401: Bad key"
    assert TrackerSettings.load().ai_endpoint == ""

    provider.status = OSError("timed out")
    assert "Could not reach https://api.example.com/v1/chat/completions" in (
        post(c, "ai/test/", SETUP).json()["message"]
    )
    assert post(c, "ai/test/", {**SETUP, "endpoint": "api.example.com"}).status_code == 400
    assert post(c, "ai/test/", {**SETUP, "model": ""}).status_code == 400


def test_a_blank_key_keeps_the_saved_one_and_off_clears_it(lead, provider):
    c = browser(lead)
    post(c, "ai/", SETUP)
    state = post(c, "ai/", {**SETUP, "apiKey": "", "model": "bigger-model"}).json()
    assert state["model"] == "bigger-model"
    assert provider.calls[-1]["headers"]["Authorization"] == "Bearer sk-test-1234567890abcd"

    state = post(c, "ai/", {"off": True}).json()
    assert not state["enabled"] and not state["hasKey"]
    assert titles.title_for("Totals are off\nmore") == "Totals are off"


def test_every_failure_falls_back_to_the_first_line(lead, provider):
    post(browser(lead), "ai/", SETUP)
    for status, raw in ((500, b"oops"), (200, b"not json"), (200, b'{"choices": []}')):
        provider.status, provider.raw = status, raw
        assert titles.title_for("Totals are off\nmore") == "Totals are off"
    provider.status = OSError("down")
    assert titles.title_for("Totals are off") == "Totals are off"


def test_the_hosts_own_generator_comes_first_and_host_values_lock(lead, provider, settings):
    post(browser(lead), "ai/", SETUP)
    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "TITLE_GENERATOR": lambda d, r: "From code"}
    assert titles.title_for("Anything") == "From code"
    assert browser(lead).get("/devtickets/settings/ai/").json()["hostGenerator"] is True

    settings.DEV_TICKETS = {**settings.DEV_TICKETS, "AI_MODEL": "pinned-model"}
    conf.clear_cache()
    state = post(browser(lead), "ai/", {**SETUP, "model": "other"}).json()
    assert state["locked"]["model"] and state["model"] == "pinned-model"
    assert provider.calls[-1]["body"]["model"] == "pinned-model"


def test_a_local_model_needs_no_key(lead, provider):
    state = post(browser(lead), "ai/", {
        "endpoint": "http://localhost:11434/v1/chat/completions", "model": "llama3.2"
    }).json()  # fmt: skip
    assert state["enabled"] and not state["hasKey"]
    call = provider.calls[-1]
    assert call["url"] == "http://localhost:11434/v1/chat/completions"
    assert "Authorization" not in call["headers"]


def test_only_people_who_may_configure_reach_ai(outsider, provider):
    c = browser(outsider)
    assert c.get("/devtickets/settings/ai/").status_code == 403
    assert post(c, "ai/", SETUP).status_code == 403
    assert post(c, "ai/test/", SETUP).status_code == 403
    assert provider.calls == []
