# Changelog

All notable changes to `django-dev-tickets` and `nuxt-dev-tickets`, which are released
together under one version. The format follows [Keep a Changelog](https://keepachangelog.com);
versions follow [Semantic Versioning](https://semver.org).

## [Unreleased]

## [0.6.0] - 2026-12-23

- AI assistants can see screenshots and move files without the bytes passing through the
  model. `tickets_download` now returns a signed link to the one attachment (10 minutes,
  no login) and a `curl` command. Alongside it come text files as text, a PDF's extracted
  text, and, for hosts that render MCP content blocks, the image downscaled to a 1600 px
  JPEG of at most 200 KB (`register_tools(..., inline_images=True)` and
  `dev_tickets.mcp.content_blocks`). It no longer returns `content_base64`.
- New tool `tickets_upload_link`: a one-use signed upload URL (10 minutes) and the `curl`
  command to send a file from disk. The upload is recorded like one from the board, as
  the user who asked.
- `tickets_attach` takes `content_text` as an alternative to `content_base64`.
- New endpoints, under the existing files prefix so proxies need no change:
  `GET /devtickets-files/signed/download/<token>/` and
  `POST /devtickets-files/signed/upload/<token>/`. New setting `PUBLIC_URL` (defaults to
  `BOARD_URL`'s origin). The `mcp` extra now installs Pillow and pypdf. Run `migrate`.

## [0.5.1] - 2026-12-15

- A ticket's comments, history and *Reported by* line show how long ago each happened ("3 hours ago"),
  with the date and time on hover. Hovering *edited* shows when a comment was edited.
- A screenshot clicked in a ticket opened from the bell shows over the ticket, not
  behind it.

## [0.5.0] - 2026-12-14

- Ticket changes can be posted to Slack and Discord, from the board's Settings →
  Integrations. Connect a Slack app's bot token and pick channels from a list, or paste
  a Discord channel's webhook URL. Each destination chooses what it posts: new tickets,
  lane moves (optionally only into some lanes), closes, assignments, priority changes
  and comments. On Slack a ticket's later changes reply in its thread. The ticket's own
  text is posted only where *Include ticket text* is on, and attachments never are.
  Posts are sent after the change commits, and `devtickets_notify` retries failures. New
  settings: `SLACK_TOKEN`, `CHAT_TIMEOUT`, `CHAT_SEND_INLINE`. Run `migrate`.
- Tickets can be created from Slack: *Create ticket* in a message's ⋯ menu opens a form
  filled in from the message. The ticket links back to it, and in a channel that is also a
  destination its later changes reply under it. People are matched on their Slack email
  and need access to the board. Settings → Integrations has the steps and a ready-made
  Slack app manifest; an app that is already connected must be reinstalled for the new
  scopes. Slack must be able to reach `/devtickets/slack/interactions/`. New setting:
  `SLACK_SIGNING_SECRET`. Run `migrate`.

## [0.4.4] - 2026-12-09

- Opening or closing a ticket on the board keeps your place. Every lane used to jump back
  to the top, and the page scrolled up, because Nuxt rebuilt the board page whenever the
  ticket in the URL changed. The board now tells its page not to. If the host page's
  `definePageMeta` sets its own `key` or `scrollToTop`, the board leaves that setting alone.

## [0.4.3] - 2026-12-09

- Dragging a card to another lane no longer flickers or lags. The target lane's highlight
  used to switch off and on whenever the card passed over another card in that lane, and
  each switch re-rendered the whole board, which was slow on a busy board. A card that
  is saving keeps its priority tag and shows its spinner by the identifier instead, so
  the card's height stays the same when you drop it.
- A card you drag is tilted slightly and casts a shadow, and the card left in its lane
  is dimmed until you drop it.
- The @mention list shows above a ticket opened from the bell. It used to open behind the
  ticket, which sat higher than usual because the bell's panel was still closing.

## [0.4.2] - 2026-12-01

- Clicking a row in the bell marks that ticket's updates read straight away, instead of
  waiting for the board to load the ticket. They used to stay unread when the board
  was not the page you landed on, or when a feed refresh came back after the click.
- Unread rows in the bell stand out: a tinted row, a dot and a bold title, with read rows
  dimmed. The old marker, a bar on the left edge, was clipped by the panel's scroll area.

## [0.4.1] - 2026-12-01

- The board, and an open ticket, re-read themselves when you come back to the page (the
  window regains focus or the tab becomes visible), so moves, new tickets and comments
  made meanwhile show without Refresh. At most once every 5 seconds, and never mid-drag.

## [0.4.0] - 2026-12-01

- Settings → Lanes: each type's hint now says what choosing it does: "Closes the ticket"
  for Done, Canceled and Duplicate (where tickets marked duplicate also land), "Do
  nothing" for the rest. The new-lane picker shows the hints too.

- Settings → AI: the model that writes ticket titles, set on the board instead of in
  code. Any OpenAI-compatible chat-completions API (OpenAI, Gemini, Anthropic,
  OpenRouter, a local Ollama): its address, key and model, tried on a sample report
  before saving. New settings `AI_ENDPOINT`, `AI_API_KEY` and `AI_MODEL` (stored by
  Settings, or fixed in `DEV_TICKETS`); a host's `TITLE_GENERATOR` still comes first.
  Migration `0005` adds them to `TrackerSettings`.

- @mentions in a ticket's description and in comments, including the report widget,
  whose description is now the same editor. Type `@` to pick a team member. They are
  told they were mentioned (the bell and the email say "mentioned you") and follow the
  ticket from then on; an edit tells only the people it adds. Stored in the markdown as
  `@[Name](mention:<id>)`, which the assistant tools can write too. Migration `0004`
  adds `TicketNotification.mentioned`.

## [0.3.0] - 2026-11-30

- `tickets_attach` assistant tool: attach a file to a ticket, sent base64-encoded. It
  goes through the same size limit, history entry and notifications as an upload from
  the board.
- `tickets_download` assistant tool: an attachment's contents, as text for text files
  and base64 for anything else. `tickets_get` now lists attachments with their id,
  type, size, uploader and date, instead of only their names.
- The board refreshes when a ticket is filed from the widget on the same page; it used to
  show the new ticket only after a reload.

## [0.2.0] - 2026-11-27

- Licensed MIT (was undecided), for both packages.
- Settings on the board (a gear in its corner, or `?settings=<tab>`): lanes, labels,
  notifications and the connection, in one dialog. The Labels button and the bell's email
  switch moved into it.
- Lanes are data (`TicketState`): add, rename, retype, reorder, hide or remove them. A
  lane's type decides whether its tickets are closed. Migration `0003` creates the seven
  lanes there were, with their keys, so existing tickets keep their state.
- The mode, hub address, key and source can be set in Settings → Connection and are
  stored in the database (`TrackerSettings`); `DEV_TICKETS` still wins and shows as
  locked. A client connection is tried before it is saved. As a hub, keys for other
  environments are made, rotated and revoked there too. New `CAN_CONFIGURE` hook.
- Assistant tools are registered without touching the database (hosts register at import);
  a client mode chosen in Settings refuses them when they run.
- `./playground/run.sh --open`: a second install with no mode set, to try setting it up
  from Settings.

- `django-dev-tickets` 0.1.0 (`python/`): the dev-ticket app as a package, with
  its own GraphQL endpoint (`/devtickets/graphql/`), file views, digest emails, MCP tool
  definitions and the `DEV_TICKETS` settings hooks. Standalone mode only.
- `nuxt-dev-tickets` 0.1.0 (`nuxt/`): the board, ticket dialog, report widget (with
  highlight on page) and notification bell as a Nuxt layer.
- Playground (`playground/run.sh`): both packages wired together with sample data.
- Hub and client modes: one board for every environment. A client forwards the same
  GraphQL schema to the hub's API (`/devtickets/api/v1/`) with a per-environment key and
  the acting person; tickets point at people matched by email, and record the source
  they came through. `devtickets_client` adds, lists, rotates and revokes keys.
  `./playground/run.sh --client` runs a hub and a client side by side.
- Fixed for host apps that render on the server (found installing it in BuilderCheck): the
  board now renders in the browser only, so it no longer fails to hydrate, and the layer
  registers PrimeVue's `v-tooltip` itself, which went missing when installed from npm or git.
  A host's typecheck also passes over the layer now (`@types/turndown` is a dependency, and
  the API client no longer leans on the host's Nitro route types).
- Fixed for a layer Nuxt fetches itself (`extends: ['github:unluckynelson/dev-tickets/nuxt#<ref>']`,
  which is how an npm app installs it, since npm cannot install from a subfolder): the dev
  server auto-imported `DevTicketsError` into the file declaring it and the app failed to
  start. The class now lives in `app/lib/errors.ts`, imported by name.
- Release tooling: `scripts/release.sh`, `scripts/check-versions.sh`, CI on every push,
  and a tag-triggered workflow that publishes to PyPI and npm and makes the GitHub release.
