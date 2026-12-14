# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

Two packages released together under one version number:

- `python/`: `django-dev-tickets` (import `dev_tickets`), a reusable Django app with its own Strawberry GraphQL schema.
- `nuxt/`: `nuxt-dev-tickets`, a Nuxt 4 layer (PrimeVue 4) that hosts `extends`. It provides `DevTicket*` components and `useDevTickets*` composables, and registers no pages.
- `playground/`: a minimal Django project plus `nuxt/.playground`, wired together for development and screenshots.

The README is the user-facing spec (settings, hub API, security rules). Keep it accurate when behaviour changes.

## Commands

Backend (run from `python/`, uses in-memory SQLite and needs no services):

```bash
python3 -m venv .venv && .venv/bin/pip install -e ".[dev,mcp]"
.venv/bin/pytest                                   # all tests
.venv/bin/pytest tests/test_hub.py::test_name      # a single test
.venv/bin/ruff check .
```

The pytest settings are `tests/settings.py`, forced with `--ds` in `pyproject.toml`.

**Schema export.** The Nuxt layer's operations are checked against `python/schema.graphql`. CI fails if the file differs from the live schema, so re-export it after any change to `types.py`, `queries.py` or `mutations.py`:

```bash
cd python && DJANGO_SETTINGS_MODULE=tests.settings .venv/bin/python -c "import django; django.setup(); \
from dev_tickets.schema import schema; print(schema.as_str())" > schema.graphql
```

Frontend (run from `nuxt/`; every script targets `.playground`):

```bash
npm install
npm run lint          # eslint (lint:fix to fix)
npm run typecheck     # nuxi typecheck .playground
npm run build
```

Both together: `./playground/run.sh` starts Django as a hub on :8300 and Nuxt on :3300 (open `/playground/` and pick a user). Add `--client` for a client install on :8301/:3301, or `--open` for an unconfigured install on :8302/:3302. To reset, delete `playground/backend/playground.sqlite3` and `.seeded`.

Release: `scripts/release.sh X.Y.Z [--dry-run]`, then `git push --follow-tags`. The version is stored in four places (`python/pyproject.toml`, `dev_tickets/__init__.py`, `nuxt/package.json` and its lock), and `scripts/check-versions.sh` fails CI if they disagree. Never bump them by hand. Write release notes under `## [Unreleased]` in `CHANGELOG.md` as changes land.

CI runs Python 3.10 to 3.13 against Django 5.1 and 5.2. Avoid syntax newer than 3.10; ruff targets `py310`.

## Backend architecture (`python/src/dev_tickets/`)

Each module starts with a docstring explaining its role and the reasons behind it. Read that docstring before changing the module.

**Three modes, one codebase.** `MODE` is `standalone`, `hub` or `client`. It can come from `DEV_TICKETS` or from the database (`TrackerSettings`, set in the board's Settings), and `DEV_TICKETS` wins (`conf.locked`). The mode is read on every request, never at import, so tests can switch it with `override_settings`.
- `endpoints.py` decides per request whether to serve from this database or forward to the hub.
- `client.py` forwards GraphQL and file requests to the hub through a single `transport` function (urllib). Tests replace it with an in-process transport (`tests/hubtools.py`).
- `hub.py` authenticates a client key (`Bearer dt_…`, stored as a SHA-256 hash) and the `X-Dev-Tickets-Actor` header, sets the actor, and then passes the request to the package's own schema and file views without changes.

**Actor and Person, not `request.user`.** Resolvers and views call `actor.actor_for(request)` / `actor.require(...)` and never read `request.user` directly. This lets the same code serve a local user and a remote person that a hub client vouches for. Everything that names somebody (reporter, assignee, follower, commenter, notification recipient) points to a `Person` (`people.py`), matched on email without regard to case. It never points to a user FK, because user IDs differ between environments.

**Every write goes through `service.py`.** GraphQL mutations, MCP tools (`mcp.py`) and the attachment view all call it. One transaction validates the change, records a `TicketEvent`, and fans out to `notify.py`, which writes one `TicketNotification` per subscriber except the actor. Email is secondary to the bell: `devtickets_notify` (run from cron) sends a digest of notifications still unread after `EMAIL_AFTER`. Do not write ticket rows directly from new entry points.

**Access.** `permissions.can_access` (the `CAN_ACCESS` hook) is the single gate for GraphQL, files and MCP. `devSupportConfig` is the one query that returns `enabled: false` instead of raising, so host layouts can call it without guarding.

**Settings and hooks** (`conf.py`). Everything lives in one `DEV_TICKETS` dict and is read when used. A hook (`CAN_ACCESS`, `TEAM`, `TITLE_GENERATOR`, `SEND_MAIL`, …) is either a callable or a dotted path that is imported on first use. Defaults are in `defaults.py`.

**Lanes are data** (`TicketState`, `states.py`, `lanes.py`). Code depends on a lane's `type` (open/completed/canceled/duplicate) and its order, never its name. Tickets store the lane's fixed `key`. Changing a lane's type between open and closed opens or closes the tickets in it.

**Slack goes both ways.** `chat.py` posts changes out through an outbox. `slack_inbound.py` receives the "Create ticket" shortcut: the signature proves it is Slack, `person_for` decides who may file, and everything must answer within Slack's three seconds. The Slack app's scopes are listed in both the README and `nuxt/app/lib/slackManifest.ts`.

**Settings → Connection** is served by plain JSON views in `settings_views.py` under `devtickets/settings/`, not by GraphQL, because GraphQL is forwarded to the hub in client mode and these views must act on the local install.

**Security invariants.** Markdown is sanitised server-side with nh3 before it is stored or emailed. Only images and PDFs are served inline, and every other upload is sent as a download. A ticket's GraphQL `id` is its identifier (`APP-12`).

## Frontend architecture (`nuxt/app/`)

- `useDevTicketsApi.ts` is the layer's own GraphQL client. It reads `runtimeConfig.public.devTickets.endpoint`, uses Django's session cookie, and handles CSRF: it fetches the token once, sends it as `X-CSRFToken`, and retries once after a 403. It shares nothing with the host app's API code.
- `useDevTickets.ts` holds the state that the board, widget and bell share, plus all GraphQL operations (as strings, kept in sync with `schema.graphql`).
- Every component hides itself when `devSupportConfig.enabled` is false. The layer never asks the host who the user is.
- Components must work in host apps that render on the server and must pass a host's typecheck. Guard `document`/`window` access.

## Conventions

- Work and commit directly on `main`; there is one maintainer and no PR flow. Don't create branches.
- Commit subjects are plain sentences that describe the outcome, with no type prefixes (for example, "Registering assistant tools no longer reads the database").
- Within a major version, migrations only add things, so that a hub can run ahead of its clients.
