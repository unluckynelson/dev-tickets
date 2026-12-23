"""Mount with `path("", include("dev_tickets.urls"))`.

`devtickets-files/` is its own prefix, apart from the GraphQL endpoint, so a reverse
proxy that sends only some paths to Django can route uploads by prefix.

`devtickets-files/signed/` holds the signed download and upload links the AI tools
hand out (`signed.py`), under the files prefix so such a proxy needs no new rule.

`devtickets/slack/interactions/` is where Slack sends the "Create ticket" shortcut
(`slack_inbound.py`); it answers 404 until that is set up.

`devtickets/api/v1/` is the hub's API for other installs (`hub.py`); it answers 404
unless `MODE = "hub"`.
"""

from django.urls import path
from django.views.decorators.csrf import ensure_csrf_cookie
from django.views.decorators.http import require_GET

from . import chat_views, endpoints, hub, settings_views, signed, slack_inbound, views

urlpatterns = [
    path("devtickets/graphql/", endpoints.graphql, name="dev_tickets_graphql"),
    path(
        "devtickets/csrf/",
        require_GET(ensure_csrf_cookie(views.csrf)),
        name="dev_tickets_csrf",
    ),
    path("devtickets-files/attachment/<int:attachment_id>/", endpoints.attachment_file),
    # Signed links for AI assistants (`signed.py`): no session, the token is the credential.
    path(
        "devtickets-files/signed/download/<str:token>/", signed.download,
        name="dev_tickets_signed_download",
    ),
    path(
        "devtickets-files/signed/upload/<str:token>/", signed.upload,
        name="dev_tickets_signed_upload",
    ),
    path("devtickets-files/<str:ref>/", endpoints.upload),
    # The Settings dialog's Connection section: always this install, never forwarded.
    path("devtickets/settings/", settings_views.settings_state),
    path("devtickets/settings/connection/", settings_views.save_connection),
    path("devtickets/settings/connection/test/", settings_views.test_connection),
    path("devtickets/settings/ai/", settings_views.ai_settings),
    path("devtickets/settings/ai/test/", settings_views.test_ai),
    path("devtickets/settings/clients/", settings_views.add_client),
    path("devtickets/settings/clients/<str:pk>/", settings_views.update_client),
    path("devtickets/settings/clients/<str:pk>/rotate/", settings_views.rotate_client),
    path("devtickets/settings/chat/", chat_views.chat_state),
    path("devtickets/settings/chat/slack/", chat_views.slack_token),
    path("devtickets/settings/chat/slack/shortcut/", chat_views.slack_shortcut),
    path("devtickets/settings/chat/slack/channels/", chat_views.slack_channels),
    path("devtickets/settings/chat/destinations/", chat_views.add_destination),
    path("devtickets/settings/chat/destinations/<str:pk>/", chat_views.update_destination),
    path("devtickets/settings/chat/destinations/<str:pk>/test/", chat_views.test_destination),
    path("devtickets/slack/interactions/", slack_inbound.interactions),
    path("devtickets/api/v1/graphql/", hub.graphql, name="dev_tickets_hub_graphql"),
    path("devtickets/api/v1/files/attachment/<int:attachment_id>/", hub.attachment_file),
    path("devtickets/api/v1/files/<str:ref>/", hub.upload),
]
