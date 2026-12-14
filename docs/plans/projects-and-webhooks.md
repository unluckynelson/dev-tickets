# Plan: Projects, and Slack / Discord notifications

Two roadmap items:

- **Projects:** several apps on one hub.
- **Webhooks:** posting ticket changes to Slack (through a bot token, with a channel
  picker) and to Discord.

Each one can ship without the other. Recommended order: **chat notifications first
(0.5.0), then projects (0.6.0)**. Chat notifications are smaller, touch fewer
invariants and are useful straight away. Projects then adds a project filter to them
with one extra field.

---

## Part 1: Projects

### What a project is

A project is a board of its own within one install: its own **prefix and numbering**
(`ROSTER-12`, `SHOP-4`), its own **name**, and the **client keys** that file into it.
This matches a *team* in Linear rather than a Linear project, because a Linear team
owns the identifier prefix.

A hub serving AutoRoster and a second app gets one project for each app. Each app's
environments (prod, staging, laptops) are still clients, and each client key belongs
to its app's project.

### Decisions

| Question | Decision | Why |
| --- | --- | --- |
| Numbering | **Per project.** `SHOP-1` exists alongside `APP-1`. | People expect it, and that's what the prefix is for. |
| Lanes | **Per project.** A new project starts with a copy of the default project's lanes. | Each app has its own workflow (one ships through QA, another doesn't). See [Lanes per project](#lanes-per-project). |
| Labels | **Shared.** | The same reasoning, and labels are cheap to share. |
| Team / assignees | **Shared** (`people.team()` unchanged). | Project membership can come later if it's ever needed. |
| Relations | **Can cross projects.** | `SHOP-4 blocks APP-12` is realistic. |
| Client key scope | Each key has a **home project**, and new tickets land there. The key can still read and write every project. | A key can already act as any person, so limiting projects adds little security but costs UI. Scoping could be a later `HubClient.projects` M2M. |
| Prefix changes | **Only while the project has no tickets.** | Identifiers appear in emails, Slack posts, commits and URLs. Allowing renames would need an alias table (possible later). |
| Existing installs | Migration creates a **default project** and puts every ticket in it. `PREFIX` continues to name that project's prefix. | Existing behaviour and identifiers stay the same, and an install with one project shows no project UI at all. |
| Standalone installs | Can have projects too. | Nothing about projects needs a hub. |

### Data model

```python
class TicketProject(TimeStampedModel):
    key = models.SlugField(max_length=20, unique=True)      # fixed, like TicketState.key
    prefix = models.CharField(max_length=10, unique=True)   # upper-case A-Z0-9, 2-10 chars
    name = models.CharField(max_length=60, unique=True)
    position = models.PositiveSmallIntegerField(default=0)
    is_default = models.BooleanField(default=False)          # exactly one; see below
    archived_at = models.DateTimeField(null=True, blank=True)
```

- `DevTicket.project = FK(TicketProject, PROTECT, null=True)`. It's nullable only so
  the migration is additive. The code treats null as the default project, and new rows
  always set it.
- `HubClient.project = FK(TicketProject, SET_NULL, null=True)`, where null means the
  default project.
- Constraint: `UniqueConstraint(project, number)`. The `unique=True` on
  `DevTicket.number` is **removed**.

**Migration 0006/0007** (schema, then data):

1. Create `TicketProject`, and add the nullable FKs and the `(project, number)` constraint.
2. Data step: create the default project (`key="default"`, `prefix` read from
   `settings.DEV_TICKETS.get("PREFIX", "DEV")`, `name` from `TEAM_NAME`), then set
   `DevTicket.project` on every row.
3. Drop `unique=True` on `number`.

> Step 3 is the one migration step that isn't purely additive. It **loosens** a
> constraint, so older code still runs against the new schema, and clients never
> write ticket rows. If the hub is rolled back after a second project has tickets, the
> unique index on `number` can't be rebuilt. The CHANGELOG must say this. Alternatively,
> keep `number` unique across all projects (one shared sequence, so `SHOP-13` follows
> `APP-12`). That's fully additive but looks odd. **Recommendation: per-project
> numbering.**

**`PREFIX` setting.** The default project's prefix is read from the row, except that
when the host sets `DEV_TICKETS["PREFIX"]`, it wins and Settings shows it locked. That
is the same rule as `conf.locked`. `states.prefix()` becomes `projects.prefix_of(project)`.

### New module: `projects.py`

It owns what `states.prefix/identifier/parse_identifier` do today, but for each project:

- `default()`: the default project, cached for the request like `states._lanes()`.
- `all_projects()`, `by_prefix()`, `by_key()`, all from the same cache, which is
  cleared on project save.
- `identifier(ticket)`: `f"{prefix}-{number}"`. `DevTicket.identifier` calls it, and
  `card_queryset()` adds `select_related("project")` so there's no N+1.
- `parse(ref) -> (project, number) | None`:
  - `"SHOP-4"`/`"shop-4"`: looked up by prefix.
  - `"4"` alone: the actor's home project when there's more than one project. With
    exactly one project it behaves as it does today.
- `home_for(actor)`: the client's project for a remote actor. For a local user it's the
  default project (or a later `DEFAULT_PROJECT` setting).
- `create/rename/reorder/archive`, following `lanes.py`. Archiving hides the project
  from pickers and the board switcher, but its tickets stay readable and linkable.

`service.find_ticket` changes to `projects.parse` plus `filter(project=…, number=…)`.
`_next_number()` takes the project: `Max("number")` filtered by project, with the same
retry on `IntegrityError` that's there now.

`Actor` gets a `project` field, set by `hub.remote_actor` from `client.project` and by
`actor_for` for local users.

### GraphQL (re-export `schema.graphql`)

Additive only, so older clients keep working against a newer hub:

- `type TicketProjectType { id(key) prefix name isDefault archived ticketCount }`
- `devSupportConfig`: adds `projects: [TicketProjectType!]!` and `homeProject: String!`.
  `prefix` stays and means the home project's prefix.
- `devTicketBoard(project: String = null)`: null means the home project.
- `devTicketLanes(project: String = null)`: counts for one project, or for all of them.
- `devTicketSearch(query, project: String = null)`: null searches every project, since
  linking can cross projects.
- `createDevTicket(..., project: String = null)`: null means the home project.
- `moveDevTicketToProject(id, project)`: renumbers the ticket into the target project
  and records a `TicketEvent` of a new kind `PROJECT` (`old`/`new` = the old and new
  identifiers). The old identifier no longer resolves, so this needs a confirm step in
  the UI. *Optional for the first cut.*
- `saveDevTicketProject`, `reorderDevTicketProjects`, `archiveDevTicketProject`:
  `CAN_CONFIGURE`-gated, like lanes.

`TicketEvent.Kind` gets `PROJECT`. Adding a choice needs no migration beyond Django's
no-op state migration.

### Lanes per project

Every `TicketState` belongs to a project, and a ticket's `state` key is resolved
against its own project's lanes.

**Model.** `TicketState.project = FK(TicketProject, CASCADE, null=True)`. It's nullable
only for the migration; the code never leaves it null. The global `unique=True` on
`key` and `name` becomes `UniqueConstraint(project, key)` and
`UniqueConstraint(project, name)`. This is the same kind of loosening as `number`, with
the same rollback note.

**Migration** (in the same data step as tickets): set every existing lane to the default
project. Keys don't change, so every ticket's `state` stays valid.

**`states.py`.** The cache becomes `{project_id: tuple[State, ...]}`, and each function
takes the project: `board_states(project)`, `by_key(project)`, `closed_keys(project)`,
`default_key(project)`, `duplicate_key(project)`, `state_name(project, key)`.
`DevTicket.is_closed/state_name/state_type` pass `self.project_id`. Clearing the cache
on any lane change clears every project's entry, which is cheap.

**Creating a project** copies the default project's lanes (key, name, type, on_board,
position), so it's usable at once. The Projects tab offers "Copy lanes from…" to pick
another source project.

**`lanes.py`.** Every function takes the project. `_new_key` and `_clean_name` check
uniqueness within that project. "The board always keeps one lane" applies to each
project. Removing a lane moves its tickets to a lane in the **same** project only.

**Code that depends on a lane's type, not its name, stays correct**, because the rules
(first board lane for new tickets, closed types close, the first `duplicate` lane for
duplicates) are applied to each project's own list.

**Moving a ticket between projects** (`moveDevTicketToProject`) maps its lane to the
target project: same key if present, otherwise the first lane of the same type,
otherwise the target's default lane. A `STATE` event is recorded when the lane changes.

**Relations across projects.** Marking a ticket a duplicate sends it to the first
`duplicate` lane of *its own* project.

**GraphQL.** `devSupportConfig.states` and `devTicketLanes`, plus the lane mutations
(`saveDevTicketLane`, `reorderDevTicketLanes`, `deleteDevTicketLane`), take
`project: String = null`, where null means the home project. That way an older client
edits the lanes of its key's project and nothing else.

**MCP.** `update` with `state` checks the key against the ticket's project, and the
refusal lists that project's lane keys. `list_tickets` with `state` and no `project`
matches the key in every project that has it.

**Frontend.** The board, the dialog's lane select and the lanes editor all read lanes
from the current project (`useDevTickets` reloads them when `projectKey` changes). The
Settings Lanes tab gets the same project select as the board when there's more than
one project.

**Chat destinations.** A lane filter (`ChatDestination.lanes`) becomes a list of
`"<project key>:<lane key>"`. The migration rewrites existing entries with the default
project's key; this is a data rewrite of a JSON field, not a schema change.

### Hub and clients

- `hub.remote_actor`: `Actor(project=client.project or default)`.
- Settings → Connection → client keys: each key row gets a **Project** select.
  `devtickets_client add --project shop` on the command line.
- A client install needs **no change** beyond upgrading. It doesn't name its project
  because its key does. An older client on a newer hub files into its key's home
  project, which is the behaviour we want.

### MCP (`mcp.py`)

- `list_tickets`: optional `project` (prefix or key). Without it, the list covers every
  project, and each row's identifier already carries its prefix.
- `create`: optional `project`. Without it, the actor's home project. Refuse with a
  clear message when there are several projects and the actor has no home project.
- New `projects` tool: list prefixes and names, so an assistant can choose one.

### Frontend (`nuxt/app`)

- **Each project has its own path, named by its prefix**, under the board's
  `base-path`:

  | Path | Shows |
  |---|---|
  | `<base>` | The home project's board. With more than one project it replaces the URL with `<base>/APP`, so the address always says which board you're on. With one project the URL stays as it is today. |
  | `<base>/SHOP` | The SHOP board. |
  | `<base>/SHOP-4` | SHOP-4 open over the SHOP board. The project comes from the identifier's prefix, so a link into another project shows that project's board behind it. |

  This uses the one path segment the host's catch-all route (`[[id]].vue`) already
  gives the board: a segment without `-<number>` is a project, and one with it is a
  ticket. Hosts change nothing. Closing a ticket goes back to `<base>/<PREFIX>`, not
  `<base>`. An unknown or archived prefix shows a "No such project" message with a link
  to the home board. Prefixes are uppercase letters and digits only (already true), so
  they never clash with a ticket identifier.
- `useDevTickets`: `projects`, `projectKey` (state, read from the path and then
  `homeProject`), and a `project` argument passed to the board, lanes and create
  operations. `prefix` becomes the current project's.
- `DevTicketBoard`: a project `Select` in the header, **shown only when there's more
  than one unarchived project**. Picking one navigates to `<base>/<PREFIX>`. Switching
  projects remounts the board (different lanes), unlike opening a ticket, which keeps
  it mounted: the page key ignores a ticket segment but not a project one.
- Links from outside the board (`BOARD_URL` in emails and Slack/Discord posts) already
  end in the identifier, so they keep working and land on the right project.
- `DevTicketWidget`: files into the home project. Show a project select only when the
  host sets a prop (`allowProjectPick`), because a widget inside an app belongs to that
  app.
- `DevTicketLinks`/`DevTicketFilters`: placeholders use the current prefix. Search
  results show the full identifier, so links across projects read correctly.
- Settings: a new **Projects** tab (`?settings=projects`), with name, prefix (locked
  once the project has tickets or when `PREFIX` is host-set) and archive, plus ordering
  by drag like the lanes editor. Connection: a project select on each client key.

### Digest, bell, email

There's no structural change, because identifiers already carry the prefix. Use
`select_related("event__ticket__project")` in `notify.deliver` and in the bell query.

### Tests

- Migration: existing tickets go to the default project, and identifiers don't change.
- Per-project numbering under concurrent creation (the retry path).
- `parse`: prefixed, lower-case, bare number with one project and with several.
- Hub: a key's project decides where tickets land, and a key without one uses the default.
- An older client (no `project` args) against a newer hub works unchanged.
- Relations across projects. Archive hides the project but keeps its tickets reachable.
- Lanes: a new project copies the default's lanes; the same key or name in two
  projects; closing and the default lane are decided for each project; removing a lane
  can't move tickets into another project; moving a ticket between projects maps its
  lane by key, then by type.
- Prefix is locked once the project has tickets, and locked when the host sets `PREFIX`.
- MCP: project filter, and the refusal on ambiguous create.

### Docs

README: a new "Several apps on one hub" section under "One board for every
environment", plus Settings → Projects, the `--project` flag and the MCP argument.
CHANGELOG: per-project numbering, and the note about rolling back.

### Later (only if needed)

Project membership for assignees, prefix aliases so renames are allowed, and key
scoping.

---

## Part 2: Slack and Discord notifications

### What it does

Whoever passes `CAN_CONFIGURE` adds **destinations** in Settings → **Integrations**:

- **Slack:** one bot token for the install. Each destination is a **channel picked from
  a searchable list** that the token can see.
- **Discord:** each destination is a **channel webhook URL** (Channel settings →
  Integrations → Webhooks). A bot isn't needed just to post.

Each destination chooses **which events** it posts and, once projects exist, **which
projects** it covers. Messages link to the ticket on the board (`BOARD_URL`).

### Where it runs

It runs only where events are recorded: **standalone or hub**. In client mode the
Integrations tab says "Set up on the hub" and stores nothing, because the client never
records a `TicketEvent`. Like Connection and AI, it's served by plain JSON views in
`settings_views.py` (or a new `integrations_views.py`) and never forwarded.

### Security first

Posting to chat **widens the audience** beyond `CAN_ACCESS`. Ticket text can contain
customer data, and screenshots certainly do. So:

- **Never post attachments** or attachment links. A board link needs a login anyway.
- **Ticket text is off by default.** Each destination has an *Include text* switch.
  When it's off, a post carries the identifier, title, what changed, who did it, the
  lane and the priority. When it's on, it also carries a plain-text excerpt (via
  `mentions.plain`) of the description or comment, truncated to 300 characters.
- **No mention injection.** Slack: escape `&`, `<` and `>` in every user-supplied string
  so `<!channel>`/`<@U…>` can't be written by a reporter. Discord: send
  `allowed_mentions: {"parse": []}` with every message and escape markdown links.
- `context_label` (the tenant something was filed from) is included only when text is
  on.
- The token and webhook URLs are secrets. Store them like `ai_api_key`, never send them
  back to the browser in full (show the last 4 characters), and redact them from
  `last_error`.
- Discord URLs are validated: `https://discord.com/api/webhooks/…` or `discordapp.com`
  only, so the hub can't be used to make requests to arbitrary URLs (SSRF).

### Settings

| Setting | Stored | Default |
| --- | --- | --- |
| `SLACK_TOKEN` | `TrackerSettings.slack_token` (lockable) | None |
| `CHAT_TIMEOUT` | host only | 5 seconds |
| `CHAT_SEND` | hook `(destination, payload) -> Result` | `dev_tickets.chat.http_send` |

`CHAT_SEND` is the single transport, like `client.transport`, so tests swap it out.

**Slack app scopes** (documented in the README with a manifest to paste):
`chat:write`, `chat:write.public` (post to public channels without inviting the bot),
`channels:read`, `groups:read` (private channels, which list only once the bot is
invited).

### Data model

```python
class ChatDestination(TimeStampedModel):
    kind = CharField(choices=[("slack", "Slack"), ("discord", "Discord")])
    name = CharField(max_length=80)                 # "#eng-bugs", or a label for Discord
    slack_channel_id = CharField(max_length=30, blank=True)
    discord_url = CharField(max_length=300, blank=True)   # secret
    events = JSONField(default=default_events)      # see below
    lanes = JSONField(default=list)                 # lane keys for "moved"; empty = any
    include_text = BooleanField(default=False)
    enabled = BooleanField(default=True)
    last_ok_at = DateTimeField(null=True)
    last_error = CharField(max_length=300, blank=True)
    last_error_at = DateTimeField(null=True)
    # added with projects: projects = M2M(TicketProject, blank=True)  # empty = all

class ChatDelivery(models.Model):                   # the outbox
    destination = FK(ChatDestination, CASCADE)
    event = FK(TicketEvent, CASCADE)
    created_at, sent_at (null), attempts (int), next_attempt_at, last_error
    unique (destination, event)

class ChatThread(models.Model):                     # Slack only
    destination = FK(ChatDestination, CASCADE)
    ticket = FK(DevTicket, CASCADE)
    ts = CharField(max_length=30)                   # the parent message's ts
    unique (destination, ticket)
```

**Event choices** (keys in `events`): `created`, `moved` (any lane change, narrowed by
`lanes`), `closed` (moved into a closed-type lane), `assigned`, `priority`, `comment`.
The default is `created`, `closed` and `comment`. Title, description, label, relation
and attachment edits aren't offered, because they're too noisy for a channel.

### Flow: `chat.py`

1. **Enqueue (in the transaction).** `service._record` calls `chat.enqueue(event)` next to
   `notify.fan_out(event)`. It writes a `ChatDelivery` for each enabled destination
   whose events (and lanes, and later projects) match. The outbox row commits or rolls
   back with the event, so nothing is posted for a change that failed. Lane moves
   from `lanes.py` housekeeping don't call `_record`, so they never post. That matches
   "nobody is notified".
2. **Send (after commit).** `transaction.on_commit(chat.kick)` starts one daemon thread
   that sends what's due. A request never waits on Slack.
3. **Coalesce.** The sender groups due rows by `(destination, ticket)` and sends **one
   message** for each group. An `update_ticket` that moved the lane and changed the
   assignee in one save makes one post with two lines, not two posts.
4. **Retry.** A failure records `last_error` and backs off (1 m, 5 m, 30 m, 2 h, then
   gives up after 5 attempts). It honours `429 Retry-After` (Slack) and `retry_after`
   (Discord). The **`devtickets_notify` cron command also sends due chat deliveries**,
   so retries need nothing new to run, and an install that kills threads (some
   serverless hosts) still gets its posts within a minute. A setting can turn off the
   thread for those hosts: `CHAT_SEND_INLINE = False`.
5. **Rows older than 2 days** are dropped without sending, like `notify.EMAIL_UNTIL`.
   That way a destination that was broken for a week doesn't flood its channel when
   it's fixed.

A destination with `last_error` shows a warning in Settings with the message and the
time it happened.

### Messages

The wording reuses `notify.summary(event)`, so the bell, email and chat all describe a
change the same way.

**Slack** (`chat.postMessage`, Block Kit):

- `created`: a parent message with a section `*<board/APP-12|APP-12> Title*`, a context
  line `Reported by Maya · Triage · High`, and the excerpt if text is on. Its `ts` is
  stored in `ChatThread`.
- Later events for the same ticket in that destination **reply in the thread**
  (`thread_ts`). `closed` also sets `reply_broadcast: true`, so it shows in the channel.
- If there's no thread (the ticket was created before the destination existed), post a
  new parent message and store its `ts`.
- `text` (the notification fallback) is always set to the plain summary.

**Discord** (webhook POST, `?wait=true` so errors come back):

- One embed: `title` = `APP-12 Title`, `url` = board link, `description` = summary
  lines, colour by lane type (the same palette as the board), and `footer` = source
  ("from staging") when the change came through a client.
- Ticket threads aren't possible here: webhooks can only post into threads in forum
  channels. That could come later (`thread_name` on create for forum channels).

### Slack channel lookup

- `GET devtickets/settings/slack/channels/?q=` calls `conversations.list`
  (`types=public_channel,private_channel`, `exclude_archived=true`, `limit=200`) and
  follows `next_cursor`. It caches the full list for 5 minutes on the server and
  filters by `q` locally. It returns `{id, name, isPrivate, isMember}`.
- `POST devtickets/settings/slack/token/` checks a token with `auth.test` before saving
  it, and shows the workspace and bot name. This is the same "tried before it is saved"
  rule as Connection and AI.
- Picker UI: a PrimeVue `AutoComplete` against that endpoint. A private channel where
  the bot isn't a member is greyed out with the hint "/invite @bot first".
- **Send test** on each destination posts "Dev Tickets is connected to #channel" and
  shows any error inline.

### Frontend

- New `DevTicketIntegrations.vue` tab (`?settings=integrations`), composable functions
  in `useDevTicketSettings.ts` (the plain JSON views, not GraphQL).
- Slack block: token field (masked, locked if host-set), workspace name once checked,
  and the destination list.
- Discord block: an "Add webhook" button with a URL field.
- Each destination: name/channel, event checkboxes, a lane multi-select when `moved` is
  checked, *Include text*, enabled, Send test, delete, and the last error.

### Tests

- Enqueue: event filters, lane filter, disabled destinations, a rolled-back transaction
  enqueues nothing, and lane housekeeping enqueues nothing.
- Coalescing: one save with several changes makes one message.
- Slack: thread parent stored, replies use `thread_ts`, closed broadcasts, missing
  thread falls back to a new parent.
- Escaping: `<!channel>` and `@everyone` in a title arrive inert, and text-off sends no
  description or comment body.
- Retry and backoff, `429` honoured, give-up after 5 attempts, 2-day expiry, secrets
  redacted from `last_error`.
- Discord URL validation rejects other hosts.
- Settings views: `CAN_CONFIGURE` gate, client mode refuses, token tested before save,
  channel list paging and cache.
- All through a fake `CHAT_SEND` and a fake Slack API transport. No network in tests.

### Docs

README: an "Integrations" bullet under Settings, a "Posting to Slack and Discord" section
(Slack app manifest, scopes, private channels, what's posted and what's never posted),
the new settings in the configuration reference, and a note in Security. CHANGELOG
entries.

---

## Build order

1. **0.5.0 chat notifications**: models and migration, `chat.py` (enqueue, send,
   coalesce, retry), Slack and Discord renderers, settings views, Integrations tab,
   cron hook-in, README.
2. **0.6.0 projects**: model and migrations, `projects.py`, lanes per project
   (`states.py`, `lanes.py`), service, hub and MCP changes, GraphQL and schema export,
   board switcher, Projects tab, the client-key project select,
   `ChatDestination.projects`, README.
3. **Later**: Discord forum threads, moving a ticket between projects (if it wasn't in
   0.6.0).

## Open questions

- Per-project numbering (recommended) or one shared sequence (fully additive)?
- Should chat posts go out from the cron command only (simpler, up to a minute late)
  or also from a thread after commit (instant, the plan above)?
- Is *Include text* off by default acceptable, given that comments are what most teams
  want to see in a channel?
