"""The Settings dialog's Integrations section: the Slack token, and the Slack channels
and Discord webhooks that ticket changes are posted to (`chat.py`).

Plain JSON views under `devtickets/settings/chat/`, like Connection and AI, and for
the same reason: they act on this install, never a hub. Only a hub or a standalone
install posts (it is where events are recorded), so on a client they refuse and the
section says to set it up on the hub.

The "Create ticket" shortcut needs the Slack app's signing secret too. Slack has no call
that checks one, so only its shape is looked at.

A token is tried (`auth.test`) and a Discord webhook fetched before either is saved,
and no secret is ever sent back in full.
"""

from __future__ import annotations

import re

from django.http import HttpRequest, JsonResponse
from django.views.decorators.http import require_http_methods

from . import chat, conf, slack_inbound, states
from .models import ChatDestination, TrackerSettings
from .settings_views import _body, _guarded, _refuse

Kind = ChatDestination.Kind


def _destination(d: ChatDestination) -> dict:
    return {
        "id": str(d.pk),
        "kind": d.kind,
        "name": d.name,
        "channelId": d.slack_channel_id,
        "urlHint": chat.discord_hint(d.discord_url),
        "events": list(d.events or []),
        "lanes": list(d.lanes or []),
        "includeText": d.include_text,
        "enabled": d.enabled,
        "lastOkAt": d.last_ok_at.isoformat() if d.last_ok_at else None,
        "lastError": d.last_error,
        "lastErrorAt": d.last_error_at.isoformat() if d.last_error_at else None,
    }


def _state() -> dict:
    token = chat.slack_token()
    return {
        "ok": True,
        "client": conf.mode() == "client",
        "slack": {
            "hasToken": bool(token),
            "tokenHint": token[:9] if len(token) > 20 else "",
            "workspace": TrackerSettings.load().slack_workspace if token else "",
            "locked": conf.locked("SLACK_TOKEN"),
            "shortcut": {
                "hasSecret": bool(slack_inbound.signing_secret()),
                "locked": conf.locked("SLACK_SIGNING_SECRET"),
            },
        },
        "topics": [{"key": k, "label": label} for k, label in chat.TOPICS],
        "lanes": [{"id": s.key, "name": s.name} for s in states.all_states()],
        "destinations": [_destination(d) for d in ChatDestination.objects.all()],
    }


def _not_client() -> JsonResponse | None:
    if conf.mode() == "client":
        return _refuse("This app is a client: set up Slack and Discord on the hub.")
    return None


@require_http_methods(["GET"])
@_guarded
def chat_state(request: HttpRequest) -> JsonResponse:
    return JsonResponse(_state())


@require_http_methods(["POST"])
@_guarded
def slack_token(request: HttpRequest) -> JsonResponse:
    """Save a bot token after Slack accepts it, or with `off: true` remove it."""
    if refused := _not_client():
        return refused
    if conf.locked("SLACK_TOKEN"):
        return _refuse("The Slack token is set in this app's settings and cannot be changed here.")
    data = _body(request)
    row = TrackerSettings.load()
    if data.get("off"):
        # The shortcut belongs to the same app, and cannot work without its token.
        row.slack_token = row.slack_workspace = row.slack_signing_secret = ""
    else:
        token = str(data.get("token") or "").strip()
        if not token.startswith("xoxb-"):
            return _refuse("Paste the app's Bot User OAuth Token; it starts with xoxb-.")
        try:
            who = chat.slack_whoami(token)
        except chat.ChatError as exc:
            return _refuse(f"Not saved: {exc}")
        row.slack_token = token[:200]
        row.slack_workspace = who["workspace"][:200]
    row.save()
    conf.clear_cache()
    return JsonResponse(_state())


@require_http_methods(["POST"])
@_guarded
def slack_shortcut(request: HttpRequest) -> JsonResponse:
    """Save the app's signing secret, which turns the "Create ticket" shortcut on, or
    with `off: true` remove it."""
    if refused := _not_client():
        return refused
    if conf.locked("SLACK_SIGNING_SECRET"):
        return _refuse("The signing secret is set in this app's settings; change it there.")
    data = _body(request)
    row = TrackerSettings.load()
    if data.get("off"):
        row.slack_signing_secret = ""
    else:
        if not chat.slack_token():
            return _refuse("Connect Slack first.")
        secret = str(data.get("signingSecret") or "").strip()
        if not re.fullmatch(r"[0-9a-zA-Z]{16,200}", secret):
            return _refuse(
                "Paste the app's Signing Secret (Basic Information → App Credentials): "
                "32 letters and digits, not a token."
            )
        row.slack_signing_secret = secret
    row.save()
    conf.clear_cache()
    return JsonResponse(_state())


@require_http_methods(["GET"])
@_guarded
def slack_channels(request: HttpRequest) -> JsonResponse:
    """Channels the token can see, filtered by `q`; `fresh=1` skips the cache."""
    if refused := _not_client():
        return refused
    token = chat.slack_token()
    if not token:
        return _refuse("Connect Slack first.")
    try:
        found = chat.slack_channels(token, fresh=request.GET.get("fresh") == "1")
    except chat.ChatError as exc:
        return _refuse(str(exc))
    wanted = request.GET.get("q", "").strip().lstrip("#").lower()
    rows = [c for c in found if wanted in c.name.lower()][:50]
    return JsonResponse({
        "ok": True,
        "channels": [
            {"id": c.id, "name": c.name, "private": c.private, "member": c.member} for c in rows
        ],
    })  # fmt: skip


def _topics(value, current: list[str]) -> list[str] | JsonResponse:
    if value is None:
        return current
    if not isinstance(value, list) or not all(v in chat.TOPIC_KEYS for v in value):
        return _refuse(f"Events must be some of {', '.join(chat.TOPIC_KEYS)}.")
    return [k for k in chat.TOPIC_KEYS if k in value]


def _lanes(value, current: list[str]) -> list[str] | JsonResponse:
    if value is None:
        return current
    known = states.by_key()
    if not isinstance(value, list) or not all(v in known for v in value):
        return _refuse("Unknown lane.")
    return list(dict.fromkeys(value))


def _apply(dest: ChatDestination, data: dict) -> JsonResponse | None:
    """The fields every destination has; a refusal, or None once they are set."""
    events = _topics(data.get("events"), dest.events or [])
    if isinstance(events, JsonResponse):
        return events
    lanes = _lanes(data.get("lanes"), dest.lanes or [])
    if isinstance(lanes, JsonResponse):
        return lanes
    dest.events, dest.lanes = events, lanes
    if "includeText" in data:
        dest.include_text = bool(data["includeText"])
    if "enabled" in data:
        dest.enabled = bool(data["enabled"])
    return None


@require_http_methods(["POST"])
@_guarded
def add_destination(request: HttpRequest) -> JsonResponse:
    """A Slack channel (`kind: slack, channelId`) or a Discord webhook (`kind: discord,
    url`), checked with the service before it is saved."""
    if refused := _not_client():
        return refused
    data = _body(request)
    kind = data.get("kind")
    dest = ChatDestination(kind=kind, events=list(chat.DEFAULT_TOPICS))
    if kind == Kind.SLACK:
        token = chat.slack_token()
        if not token:
            return _refuse("Connect Slack first.")
        channel_id = str(data.get("channelId") or "").strip()
        try:
            channel = next((c for c in chat.slack_channels(token) if c.id == channel_id), None)
        except chat.ChatError as exc:
            return _refuse(str(exc))
        if channel is None:
            return _refuse("Slack does not list that channel for this token.")
        if ChatDestination.objects.filter(kind=kind, slack_channel_id=channel.id).exists():
            return _refuse(f"#{channel.name} is already set up.")
        dest.slack_channel_id, dest.name = channel.id, f"#{channel.name}"[:100]
    elif kind == Kind.DISCORD:
        url = str(data.get("url") or "").strip()
        if not chat.discord_url_ok(url):
            return _refuse(
                "Paste the webhook URL from Discord (Channel settings → Integrations → "
                "Webhooks); it starts with https://discord.com/api/webhooks/."
            )
        if ChatDestination.objects.filter(kind=kind, discord_url=url).exists():
            return _refuse("That webhook is already set up.")
        try:
            who = chat.discord_whoami(url)
        except chat.ChatError as exc:
            return _refuse(f"Not saved: {exc}")
        dest.discord_url = url
        dest.name = (str(data.get("name") or "").strip() or who["name"] or "Discord")[:100]
    else:
        return _refuse("Kind must be slack or discord.")
    if refused := _apply(dest, data):
        return refused
    dest.save()
    return JsonResponse(_state())


def _find(pk: str) -> ChatDestination | None:
    return ChatDestination.objects.filter(pk=pk).first() if str(pk).isdigit() else None


@require_http_methods(["POST"])
@_guarded
def update_destination(request: HttpRequest, pk: str) -> JsonResponse:
    """Change what a destination posts, rename a Discord one, or `delete: true`."""
    if refused := _not_client():
        return refused
    dest = _find(pk)
    if dest is None:
        return _refuse("No such destination.", 404)
    data = _body(request)
    if data.get("delete"):
        dest.delete()
        return JsonResponse(_state())
    if refused := _apply(dest, data):
        return refused
    name = str(data.get("name") or "").strip()
    if name and dest.kind == Kind.DISCORD:
        dest.name = name[:100]
    dest.save()
    return JsonResponse(_state())


@require_http_methods(["POST"])
@_guarded
def test_destination(request: HttpRequest, pk: str) -> JsonResponse:
    """Post a "connected" message now; `ok: false` and the reason when it fails."""
    if refused := _not_client():
        return refused
    dest = _find(pk)
    if dest is None:
        return _refuse("No such destination.", 404)
    try:
        chat.test_post(dest)
    except chat.ChatError as exc:
        return JsonResponse({"ok": False, "message": chat._redact(str(exc), dest)})
    return JsonResponse({"ok": True, "message": f"Posted a test message to {dest.name}."})
