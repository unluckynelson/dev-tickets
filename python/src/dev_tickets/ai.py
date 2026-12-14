"""Titles written by a model that the board's Settings → AI points at.

One protocol covers every provider: OpenAI's chat completions, which OpenAI itself,
Google Gemini, Anthropic, OpenRouter, Ollama and most others also answer. Settings
holds the endpoint (its base URL, e.g. `https://api.openai.com/v1`), a key and a model
name, stored like the hub connection (`conf.STORED`); `DEV_TICKETS` may fix any of
them instead, and then wins.

A host's own `TITLE_GENERATOR` still comes first (`titles.title_for`), so an app that
writes titles in code, against its own budgets say, keeps doing so. Every way a call
can fail falls back to the description's first line: filing a ticket never waits on,
or fails over, a title.

Everything goes through `transport`, one function over the standard library's
urllib, so tests can answer for the provider.
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import conf

log = logging.getLogger(__name__)

# Short: a title is written while the person filing waits, and a hub client's own
# wait for the hub (HUB_TIMEOUT, 10s by default) must not run out first.
TIMEOUT = 8
MAX_INPUT = 4000

PROMPT = (
    "Write a title for this bug report or feature request in a software product's issue "
    "tracker: 3 to 8 words, plain English, naming the screen and the problem or the wish, "
    'e.g. "Calendar jumps after moving an event". The report may be in another language; '
    "the title is always English. Reply with the title only, no quotes or full stop."
)


class AiError(Exception):
    """A call that did not produce a title, worded for the person in Settings."""


@dataclass(frozen=True)
class Setup:
    endpoint: str
    key: str
    model: str


def setup() -> Setup | None:
    """What Settings → AI (or DEV_TICKETS) points at; None while it is not set up.
    A key is optional: a model served locally (Ollama, say) wants none."""
    endpoint = str(conf.get("AI_ENDPOINT") or "").strip()
    model = str(conf.get("AI_MODEL") or "").strip()
    if not endpoint or not model:
        return None
    return Setup(endpoint, str(conf.get("AI_API_KEY") or "").strip(), model)


def completions_url(endpoint: str) -> str:
    """The base URL people paste, with `chat/completions` added unless it is there."""
    base = endpoint.strip().rstrip("/")
    return base if base.endswith("/chat/completions") else f"{base}/chat/completions"


def transport(url: str, body: bytes, headers: dict, timeout: float) -> tuple[int, bytes]:
    """POST `body` to `url`: (status, response body). Raises OSError when unreachable."""
    request = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def _problem(status: int, raw: bytes) -> str:
    """The provider's own error message when it gives one (OpenAI-style or a list)."""
    try:
        data = json.loads(raw)
    except ValueError:
        data = None
    if isinstance(data, list) and data:
        data = data[0]
    if isinstance(data, dict):
        error = data.get("error", data)
        message = error.get("message") if isinstance(error, dict) else error
        if message:
            return f"The AI provider answered {status}: {str(message)[:300]}"
    return f"The AI provider answered {status}."


def complete(found: Setup, text: str) -> str:
    """The model's title for `text`, cleaned; AiError when there is none."""
    body = json.dumps({
        "model": found.model,
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": text[:MAX_INPUT]},
        ],
    }).encode()  # fmt: skip
    headers = {"Content-Type": "application/json", "Accept": "application/json"}
    if found.key:
        headers["Authorization"] = f"Bearer {found.key}"
    url = completions_url(found.endpoint)
    try:
        status, raw = transport(url, body, headers, TIMEOUT)
    except (OSError, ValueError) as exc:  # unreachable, timed out, a malformed URL
        raise AiError(f"Could not reach {url}: {exc}") from exc
    if status >= 300:
        raise AiError(_problem(status, raw))
    try:
        answer = json.loads(raw)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AiError("The answer was not a chat completion; check the endpoint.") from exc
    return clean(answer)


def clean(answer) -> str:
    """Models wrap a title in quotes, end it with a full stop and add a line of chat."""
    lines = [ln.strip() for ln in str(answer or "").splitlines() if ln.strip()]
    return lines[0].strip("\"'“”*#").rstrip(".").strip()[:120] if lines else ""


def title(description: str) -> str:
    """A title from the configured model, or "" when there is no model or it failed."""
    found = setup()
    if found is None or not description.strip():
        return ""
    try:
        return complete(found, description)
    except AiError as exc:
        log.warning("AI title failed: %s", exc)
        return ""


SAMPLE = "When I export the invoices to Excel the totals row is missing for the last week."


def probe(found: Setup) -> dict:
    """Try a setup before it is saved: a title for a sample report, or why not."""
    try:
        written = complete(found, SAMPLE)
    except AiError as exc:
        return {"ok": False, "message": str(exc)}
    if not written:
        return {"ok": False, "message": "The model answered with no title."}
    return {"ok": True, "message": "", "title": written}
