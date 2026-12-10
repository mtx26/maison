# maison

Home core. It holds the production stack that runs [Tempo](https://github.com/mtx26/Tempo) (the planner) and
[coachbox](https://github.com/mtx26/coachbox) (the coach's e-mails), and it will hold **Lia**, the
conversational assistant that uses Tempo (and later other services) through their MCP servers,
with the Home Assistant integration that brings Lia into Assist.

Each service lives in its own repository and publishes its own container image; this repository
only assembles them. It contains no secret and no personal value: secrets are Docker secrets
created from files that Git ignores, and the variables of the stack come from `deploy/.env`
(ignored), copied from the commented template [`deploy/.env.example`](deploy/.env.example).

## Contents

- [Repository layout](#repository-layout)
- [Lia](#lia)
- [Checks](#checks)
- [Stack variables](#stack-variables)
- [Swarm deployment (Portainer)](#swarm-deployment-portainer)
- [Backups](#backups)

## Repository layout

| Path | Content |
|---|---|
| [`deploy/stack.yml`](deploy/stack.yml) | Swarm stack: Tempo (PostgreSQL, migrations, API, worker, real-time relay, routing and its data update, backups) and coachbox. |
| [`deploy/.env.example`](deploy/.env.example) | Commented template of the stack variables (image versions included). |
| [`deploy/make_swarm_secrets.py`](deploy/make_swarm_secrets.py), [`deploy/push_secrets.sh`](deploy/push_secrets.sh) | Secret files in `deploy/secrets/swarm/` (ignored by Git), then their creation on the server over SSH. |
| [`deploy/backup/restore_drill.sh`](deploy/backup/restore_drill.sh) | Restore drill of the daily backup. |
| [`tests/contract/check_stack.py`](tests/contract/check_stack.py) | Contract between the stack and the images it runs. |
| [`lia/`](lia) | Lia, the conversational assistant: its Python project, tests and image. |
| [`custom_components/lia/`](custom_components/lia), [`hacs.json`](hacs.json) | Home Assistant integration (HACS) that brings Lia into Assist. |
| [`homeassistant/`](homeassistant) | Test project of that integration (pytest, Ruff, mypy). |

## Lia

Lia is the home's conversational assistant: it holds the conversation with Gemini (Vertex AI)
for Home Assistant's Assist and uses the services of the home through their MCP servers. It
knows none of them: each service brings its instructions, tools and rules through its MCP
server, and its own Home Assistant integration. Tempo is the first (its server for Lia: Tempo's
ARCHITECTURE.md §2). Not deployed yet: the production conversation still runs in Tempo.

- **API for Home Assistant** (port 8000, bearer token `lia_ha_token`): `POST /v1/conversation`
  (`text`, `conversation_id`, `user_id`; header `Idempotency-Key`, relayed to the server that
  leads the turn, which keeps the reply with its effects: same key, same reply; another message,
  409), `GET` / `PUT /v1/llm` (Gemini model), `GET /v1/conversations?user_id=` (the person's
  conversations, the last one used first: `id`, `title`, `updated_at`),
  `GET /v1/history?user_id=&conversation_id=` (every message of one, a reply with its `display`;
  the person's last one without `conversation_id`), `GET /health`. The reply is the server's, with
  `servers` (the servers of the turn) and `display`: blocks to show beside the text, from the
  servers (the leading server's reply `display`, a plain result's `_meta` `lia/display`), each
  `{"element", "title", "text", "data", "actions", "server"}`; Lia's card draws a block with the
  element a service's integration defines (else its `text`), and an action says its words in the
  conversation. Gemini unavailable: the reply says so, nothing is changed.
  Server unreachable: 503.
- **A message**: Lia connects to every server of `LIA_SERVERS` and gives the model their
  instructions (one section per server when there are several) and their tools (a tool name
  already served by an earlier server is left out); a server out of reach is skipped and named to
  the model (all out of reach: 503). The first server that serves the turn's tools (marked
  `lia/protocol`) leads the turn: Lia starts it (`start_turn`), the model reads the prompt it
  writes, its tools run through the turn it keeps (`_meta` `lia/turn`), and it ends the turn with
  the model's text (`end_turn`) or an interruption (`interrupt_turn`), writing the reply; another
  server with these tools is left out. The tools of the other servers are plain calls (a result's
  `_meta` `lia/changed`: something changed). Without a leading server, Lia writes the reply (the
  model's text). Tools marked `lia/first` run first; a budget of 90 s without a new model call,
  an answer cut or empty, ends the turn. One message at a time per person (a lock in memory: one
  replica).
  `changed`: the leading server's reply says so, or a plain call did (its `_meta` `lia/changed`).
  Known limits with several servers (failures are rare: not handled, the owner's choice of 08/12):
  a failure after a plain call says nothing was changed although the plain server may have changed
  something; a network failure of any server during the message ends the whole message (503);
  servers are connected one after another, each within `LIA_CALL_TIMEOUT_SECONDS`; plain calls
  carry no user.
- **State** (SQLite in `LIA_DATA_DIR`, `/data` in the image): the conversations of each person
  (Home Assistant user), like a chatbot (the owner's requests of 08/12): several per person, each
  named after its first message and kept with its messages (a reply with its blocks). A message
  names its conversation (`conversation_id`, `lia-` and hexadecimal, made by Lia's card); without
  one (Assist's dialog, voice), it continues the person's last conversation (none yet: a new
  one). The last 40 messages of the conversation, each with its answer, are given back to the
  model; messages older than 30 days are deleted (at start and with each message), a
  conversation with its last one. The conversation is also the thread at the server: a request
  waiting for an answer is answered in the conversation where it was asked, not in another (the
  owner's choice of 08/12). Without a Home Assistant user (a voice satellite), one shared set of
  conversations, and the server's default user. Lia 0.1.3 turns the single memory of each person
  kept before into their first conversation (at start, once; a request then waiting at Tempo, in
  the former thread `lia`, is no longer answerable: ask it again). An earlier history can be
  imported once into the person's last conversation (`python -m lia.import_history <user id>`,
  JSON lines on standard input; `""` for the shared memory). The model chosen (logged, not
  audited).
- **Settings** (`LIA_*`, secrets in `/run/secrets`): `lia_ha_token`; `LIA_SERVERS`, JSON
  `{"name": "MCP endpoint URL"}`, in order, each with its token in the secret
  `lia_<name>_token`; `LIA_CALL_TIMEOUT_SECONDS` (120, one call to a server); `LIA_LLM_MODEL` (default
  `gemini-3.5-flash`, chosen by the model bench of 08/12),
  `LIA_VERTEX_PROJECT_ID`, `LIA_VERTEX_REGION`, `lia_gcp_credentials` (service-account key).
- **Checks** (from `lia/`): `uv run ruff format --check .`, `uv run ruff check .`,
  `uv run mypy src tests`, `uv run pytest`. The tests against a real Tempo
  (`tests/test_with_tempo.py`: its package, PostgreSQL, its MCP server over HTTP, the model
  scripted; the only place Tempo appears, as the first server) run with `LIA_TEST_DATABASE_URL`
  (a PostgreSQL where a database can be created); skipped otherwise.

### Home Assistant integration

The integration `lia` (HACS, this repository as a custom repository) adds a conversation agent
« Lia » to Assist. Its configuration asks Lia's URL and token (`lia_ha_token`); it checks them
with `GET /v1/llm` and asks the token again when Lia refuses it. Each message goes to
`POST /v1/conversation` with an idempotency key (one retry on a dropped connection, same key).
After each reply it fires the event `lia_reply` (`servers`: the servers of the turn; `reply`: Lia's
response): the integration of each service acts on its own, such as Tempo's, which refreshes its
entities after a change or a preview. The options choose the Gemini model
(`PUT /v1/llm`). No button, service or form changes data: the conversation stays the only way.
Lia's card (`custom:lia-card`) holds the person's conversations, like a chatbot (Lia 0.1.3 or
later): a list (websocket `lia/conversations`), a « Nouvelle » button, and every message of the
open conversation with its blocks (websocket `lia/history`), since Assist's dialog shows none. It
opens the conversation named by the page's address (`?conversation=<id>`, the link of a
notification such as Tempo's for a change to confirm), else the last one used. A message still
being answered stays shown, with its answer when it comes, when the card is recreated on the
same page (a change of page). The agent sends
Lia the conversation of the card (an id `lia-…`); Assist's dialog (a new ULID each time) sends
none and continues the person's last conversation.
To use it, choose « Lia » as the conversation agent of the Assist pipeline.
Its versions are the `vX.Y.Z` releases of this repository (the CI publishes one for each
`vX.Y.Z` tag equal to the `version` of `custom_components/lia/manifest.json`): HACS shows and
offers them instead of a commit. The `lia-vX.Y.Z` tags are those of Lia's image.

The integration also serves Lia's card, loaded on every dashboard (`/lia_static/lia-card.js`, no
resource to declare): « Lia » in the card picker (*Add card*), or `type: custom:lia-card`
(options `title` and `agent_id`, by default `conversation.lia_assistant`, also in the card's
visual editor). Alone in a *Panel* view (for example a « Lia » dashboard), it takes the
screen's height: its messages scroll inside it, the last one shown, and the field stays at the
bottom. It holds the conversation with Lia's agent (`conversation/process`);
the display blocks of a reply come with it (the speech's `extra_data.display`). Each block is
drawn by the element its service's integration defines (`element`, such as Tempo's
`tempo-plan-preview`), else as its title and text; its actions are buttons that say their words
(`say`) in the conversation, only those of the last reply enabled. Until Lia is in
production, Tempo's integration keeps its own agent and its model option; both are removed from
Tempo once Lia has replaced it (step E7 of the migration).
Checks (from `homeassistant/`, Linux): `uv run ruff format --check . ../custom_components/lia`,
`uv run ruff check . ../custom_components/lia`, `uv run mypy`, `uv run pytest`.

## Checks

The CI ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)) checks, on each push to `main`,
pull request and manual run, with the versions of `deploy/.env.example`:

- `docker stack config`: the stack as Docker Swarm reads it;
- `tests/contract/check_stack.py`: it runs each image (`tempo-backend`, `coachbox`, `lia`)
  without network, reads the settings classes of `api`, `worker`, `migrate`, `coachbox` and `lia`
  (not yet the relay and the routing update), and checks for these services that every
  `TEMPO_*`, `COACHBOX_*` or `LIA_*` variable is one of their settings (for Lia, that each server
  of `LIA_SERVERS` has its `lia_<name>_token`), that every mounted secret is read, and
  that every required setting is supplied, and that `api` reaches MOTIS;
- that the scripts parse.
- Lia (`lia/`) and its Home Assistant integration: their checks, hassfest and the HACS
  validation.

Locally, with Docker: `python3 tests/contract/check_stack.py` (another version:
`TEMPO_VERSION=X.Y.Z python3 tests/contract/check_stack.py`).

## Stack variables

The settings of Tempo's images (`TEMPO_*` variables and `tempo_*` secrets) are described in
[Tempo's README](https://github.com/mtx26/Tempo#configuration). The stack adds:

| Setting | Service | Purpose |
|---|---|---|
| `TEMPO_VERSION`, `TEMPO_REGISTRY` (default `ghcr.io/mtx26`), `TEMPO_API_PORT` (default `18000`) | all Tempo services | Release of the `tempo-backend` and `tempo-routing` images; their registry; port published by `api` on the node. |
| `LIA_VERSION`, `LIA_PORT` (default `18001`), secrets `tempo_lia_token`, `lia_ha_token` and `lia_coachbox_token` | lia (and api, coachbox) | Release of the `lia` image; port published by `lia` on the node, for Home Assistant. `LIA_SERVERS` is set in the stack (`tempo`: `http://api:8000/mcp`, `coachbox`: `http://coachbox:8000/mcp`); Tempo's `tempo_lia_token` is mounted in `api` and, as `lia_tempo_token`, in `lia`; `lia_coachbox_token` in `lia` and, as `coachbox_lia_token`, in `coachbox`; `lia_ha_token` is the token of Lia's Home Assistant integration; `tempo_gcp_credentials` is mounted as `lia_gcp_credentials` (Gemini, project `TEMPO_VERTEX_PROJECT_ID`). |
| `COACHBOX_PORT` (default `18002`), secret `coachbox_ha_token` | coachbox | Port published by `coachbox` on the node, for its Home Assistant integration (notification of a coach plan not imported, `GET /v1/problems`); the token of that integration. |
| `COACHBOX_VERSION`, `COACHBOX_IMAP_HOST`, `COACHBOX_IMAP_USER`, `COACHBOX_SENDER`, `COACHBOX_AUTHSERV_ID`, `COACHBOX_SINCE`, secret `coachbox_imap_password` | coachbox | Coach e-mail service (see the coachbox README): image version; IMAP mailbox, read in read-only mode; exact address of the coach; receiving server whose DMARC/DKIM verdict alone is trusted (first word of its `Authentication-Results` header, for example `mx.google.com`); ISO 8601 date-time with time zone before which no sent e-mail is read (mandatory in the stack: the time Tempo without e-mails was deployed, see [step 12](#swarm-deployment-portainer); an empty value prevents coachbox from starting); application password of the mailbox. The stack also gives it `COACHBOX_TEMPO_URL` (`http://api:8000`), `tempo_api_token` mounted as `coachbox_tempo_token`, `TEMPO_VERTEX_PROJECT_ID`, and `tempo_gcp_credentials` mounted as `coachbox_gcp_credentials`. |

## Swarm deployment (Portainer)

The user deploys manually through Portainer on the server (Docker Swarm). The
[`deploy/stack.yml`](deploy/stack.yml) stack is self-contained: GHCR images, no repository file
to mount.

1. **Images**: each service publishes its own. Tempo's CI publishes `ghcr.io/mtx26/tempo-backend`
   and `tempo-routing` (MOTIS v2.11.4 + Belgian configuration) for each `vX.Y.Z` tag of
   [mtx26/Tempo](https://github.com/mtx26/Tempo) (the version to pin in `TEMPO_VERSION`; what the image reads:
   [its image contract](https://github.com/mtx26/Tempo#container-image-contract)), and coachbox's CI publishes
   `ghcr.io/mtx26/coachbox` for each tag of [mtx26/coachbox](https://github.com/mtx26/coachbox)
   (`COACHBOX_VERSION`). This repository's CI publishes `ghcr.io/mtx26/lia` for each
   `lia-vX.Y.Z` tag (`LIA_VERSION`). PostgreSQL and its backup use the official `postgres:16.16-alpine3.24`
   image, the exact tested version, also pinned by digest in the stack. The images are public:
   no registry needs to be declared in Portainer.
2. **Server**: MOTIS and the data update run on the manager node (shared local volume). Plan for
   about 8 GB of free RAM (MOTIS: 6 GB maximum).
3. **Home Assistant access**: Home Assistant runs as a container with `host` networking, so
   each service it calls publishes one port on the node (`host` mode): `api`
   (`TEMPO_API_PORT`, default `18000`), `lia` (`LIA_PORT`, `18001`) and `coachbox`
   (`COACHBOX_PORT`, `18002`). The integrations use `http://<server IP>:<port>`; each token is
   mandatory. Do not open these ports to the Internet (router or firewall): no service limits
   failed attempts.
4. **Secrets**: `python deploy/make_swarm_secrets.py` writes the 11 files into
   `deploy/secrets/swarm/` (ignored by Git). The database password, the database URL and the
   tokens are generated once. The validated keys are copied from `deploy/secrets/`, where
   `tempo_bmc_partner_key`, `tempo_gcp_credentials` and `coachbox_imap_password`
   (the password of the mailbox read by coachbox) must exist first. Then
   `sh deploy/push_secrets.sh <ssh host>` creates them on the server through SSH standard input
   (no value is displayed; existing secrets are kept): `tempo_owner_db_password`,
   `tempo_owner_database_url`, `tempo_api_token`, `tempo_calendar_token`,
   `tempo_bmc_partner_key`, `tempo_gcp_credentials`, `coachbox_imap_password`,
   `tempo_lia_token`, `lia_ha_token`, `lia_coachbox_token` and `coachbox_ha_token`. There is a
   single PostgreSQL role, `tempo_owner`, which owns the schema: `migrate`, `api` and `worker`
   receive `tempo_owner_database_url` under the name `tempo_database_url`. This role is a
   superuser in the official image (an accepted choice, decision 13 in Tempo's
   [ARCHITECTURE.md](https://github.com/mtx26/Tempo/blob/main/ARCHITECTURE.md): personal use,
   database never published). Coming from a Tempo checkout (up to Tempo 0.13.0 the stack lived
   there): copy its three validated keys above and its `deploy/secrets/swarm/` folder into this
   repository's `deploy/secrets/`; Tempo's development stack keeps using the keys there.
5. **Stack**: *Stacks > Add stack*, name `tempo`, *Web editor* = content of `deploy/stack.yml`,
   *Environment variables* (values in `deploy/.env`, ignored by Git, copied from the commented
   template `deploy/.env.example`): `TEMPO_VERSION` (the `X.Y.Z` release to deploy), `LIA_VERSION`,
   `TEMPO_VERTEX_PROJECT_ID`, `COACHBOX_VERSION`, `COACHBOX_IMAP_HOST`, `COACHBOX_IMAP_USER`,
   `COACHBOX_SENDER`, `COACHBOX_AUTHSERV_ID`, `COACHBOX_SINCE`; optionally `TEMPO_REGISTRY`
   (default `ghcr.io/mtx26`), `TEMPO_API_PORT` (default `18000`), `LIA_PORT` (default
   `18001`) and `COACHBOX_PORT` (default `18002`). A missing value blocks the
   deployment and names the variable. *Deploy the stack*.
6. **First start**: `migrate` creates the schema. `routing-update` downloads the GTFS and OSM
   data (about 1 GB), then `routing` imports the graph (about 4 min; its health stays "starting"
   until then). Check that `tempo_api` is healthy and that the `/health` endpoint of
   `tempo_rt-relay` shows no `last_error`.
7. **Home Assistant**: in HACS, add the custom repository
   `https://github.com/mtx26/Tempo` (category *Integration*), download "Tempo",
   restart, then add the Tempo integration: URL `http://<server IP>:18000`, token =
   `deploy/secrets/swarm/tempo_api_token`, "Verify SSL certificate" unchecked (internal network),
   then the phone's `device_tracker`. Then, in the integration options (*Configure*), paste the
   university timetable iCal URL (https).
8. **Upgrade**: once the `vX.Y.Z` release of Tempo is published, take a backup, then *Update
   the stack* with the new `TEMPO_VERSION` (stop-first, automatic rollback if the start fails). Update `deploy/.env.example` here too: the CI checks
   the stack against the images of its versions.
   **Rolling back to a version with an older schema**: first downgrade the schema with the
   **newer** image (the only one that knows its migrations), then deploy the older version:
   `docker run --rm --network <backend network> -e TEMPO_DATABASE_URL=<owner URL>
   ghcr.io/mtx26/tempo-backend:<newer> python -m tempo.db downgrade <revision>` (for 0.6.x:
   `0007`). The downgrade keeps the data the older schema can hold; otherwise, restore the
   backup taken before the upgrade. Read Tempo's
   [schema migration notes](https://github.com/mtx26/Tempo#schema-migration-notes) before
   upgrading or rolling back. Rolling back from 0.10.0 or later to 0.9.x: the 0.9.x stack
   declares `tempo_ics_url` as an external secret, and Swarm refuses to deploy a stack whose
   external secret is missing; create it again first if it was removed (step 13).
9. **Phone calendar** (optional): publish only the `/calendar/` path through a Cloudflare tunnel
   (*Zero Trust > Networks > Tunnels > Public Hostname*: path `^/calendar/`, service
   `http://localhost:18000`, without a Cloudflare Access application on that hostname, because a
   calendar client cannot authenticate to it). Then subscribe on the iPhone to
   `https://<host>/calendar/<tempo_calendar_token>.ics` (*Settings > Calendar > Accounts > Add
   Account > Other > Add Subscribed Calendar*). The URL is the secret: regenerating it means a
   new secret and a new subscription.
10. **Changing the API token**: only one token is accepted. Create the new secret, mount it as
    `tempo_api_token` in `api` and as `coachbox_tempo_token` in `coachbox` (*Update the stack*),
    then enter it in Home Assistant (reauthentication). The old token stops working immediately.
11. **Switching from a two-role stack** (`tempo-postgres` image, application role `tempo_app`):
    take a backup, then *Update the stack* with the new `deploy/stack.yml` and the new
    `TEMPO_VERSION`. Nothing else is required. The `pgdata` volume is reused as is by
    `postgres:16.16-alpine3.24` (the base of the former image: same PostgreSQL 16 and same C
    library, hence the same collations). The switch itself migrates no data. When it is chained
    with step 12 and the new `TEMPO_VERSION`, however, `migrate` upgrades from 0017 to the latest
    revision, 0033, data migrations included: hence the backup. `migrate`, `api` and `worker`
    connect with the owner role through the existing `tempo_owner_database_url` secret. After
    checking (`tempo_api` healthy, "backup ok" for the day's backup), the
    `tempo_app_db_password` and `tempo_database_url` secrets are no longer used
    (`docker secret rm tempo_app_db_password tempo_database_url`). The `tempo_app` role can stay,
    unused, or be removed:
    `docker exec -i <postgres container> psql -U tempo_owner -d tempo -c 'REASSIGN OWNED BY tempo_app TO tempo_owner' -c 'DROP OWNED BY tempo_app' -c 'DROP ROLE tempo_app'`
    (the role owns no object: only its permissions disappear). Until this clean-up is done, the
    former stack remains usable for a rollback.
12. **Switching to coachbox** (Tempo no longer reads the coach's e-mails): Tempo first, coachbox
    second, so that coachbox never talks to an API that ignores sources (a rejection is only
    returned at the next change of the session). Take a backup. Production still runs on the
    `main` stack (two roles, `grant-runtime` in `migrate`, migration 0017): first chain step 11
    with the `deploy/stack.yml` from before M2 (commit `921a7cc` of Tempo's repository:
    `git show 921a7cc:deploy/stack.yml` there) and the new `TEMPO_VERSION`, then continue with this
    step. That deployment is Tempo without e-mails: `migrate` upgrades to 0031 (or later) and the
    worker no longer reads the mailbox (it ignores the former `TEMPO_TRAINING_*` variables and the
    `tempo_training_imap_password` secret). Note the time of this deployment, time zone
    included. Once `tempo_api` is healthy, create the `coachbox_imap_password` secret (the same
    password: rename `deploy/secrets/tempo_training_imap_password`, then run
    `make_swarm_secrets.py` and `push_secrets.sh`). Then *Update the stack* with the new
    `deploy/stack.yml` and the `COACHBOX_*` variables (the values of the former
    `TEMPO_TRAINING_IMAP_HOST`, `TEMPO_TRAINING_IMAP_USER`, `TEMPO_TRAINING_ALLOWED_SENDER` and
    `TEMPO_TRAINING_AUTHSERV_ID`), including `COACHBOX_SINCE` set to the noted time (ISO 8601 with
    time zone, for example `2026-01-01T10:00:00+01:00`), and remove the four `TEMPO_TRAINING_*`
    variables. coachbox never reads e-mails sent before that time, which Tempo already imported
    (sources `coach_plan`, `email`): no duplicates. The setting can stay: after 14 days it no
    longer excludes anything. The `tempo_training_imap_password` secret is no longer used
    (`docker secret rm tempo_training_imap_password`). The former Tempo read the mailbox every
    30 minutes: a coach e-mail received in the half hour before Tempo's deployment may have been
    read by neither service. Check the mailbox and, if needed, give its sessions in the
    conversation. Sessions imported before remain in the history, but the coach no longer
    updates them: a correction or cancellation sent by the coach after the switch for one of them
    (sources `coach_plan`, `email`) creates a duplicate `coach` session or cancels nothing. Clean
    it up manually in the conversation.
13. **University iCal URL in Home Assistant** (Tempo 0.10.0: the worker no longer reads the
    `tempo_ics_url` secret). Update the integration first (HACS): its options show the iCal
    fields once the backend serves `/v1/ics`. Then upgrade (step 8) with the new
    `deploy/stack.yml`, which no longer mounts the secret; the former stack also works, the
    worker ignores it. Until the URL is entered, the timetable is no longer synchronised (the
    classes already imported stay). In Home Assistant, *Settings > Devices & services > Tempo >
    Configure*: paste the URL (the content of `deploy/secrets/tempo_ics_url`) into "University
    timetable iCal URL" and submit. The worker synchronises it at its next round: reopen the
    options a minute or two later, the last synchronisation reads `ok`. The secret is then
    unused, but the 0.9.x stack declares `tempo_ics_url` as an external secret, and Swarm refuses
    to deploy a stack whose external secret is missing: keep it as long as a rollback to 0.9.x
    remains possible, or create it again before such a rollback (step 8). Once no rollback is
    planned, remove it (`docker secret rm tempo_ics_url`) and the files
    `deploy/secrets/tempo_ics_url` and `deploy/secrets/swarm/tempo_ics_url`.
14. **Switching to Lia** (the conversation moves from Tempo's agent to Lia; Tempo 0.15.0 or
    later). Take a backup. Run `make_swarm_secrets.py`, then `push_secrets.sh`: they add
    `tempo_lia_token` and `lia_ha_token` and keep the existing secrets. *Update the stack* with
    the new `deploy/stack.yml`, the new `TEMPO_VERSION` and `LIA_VERSION` (other variables
    unchanged). Check that `tempo_api` and `tempo_lia` are healthy. In Home Assistant, update the
    Tempo integration (HACS), add the custom repository `https://github.com/mtx26/maison`
    (category *Integration*), download "Lia", restart, then add the Lia integration: URL
    `http://<server IP>:18001`, token = `deploy/secrets/swarm/lia_ha_token`, "Verify SSL
    certificate" unchecked. In its options, choose the Gemini model. In *Settings > Voice
    assistants*, choose « Lia » as the conversation agent of the pipeline. Optionally add a
    dashboard card of type `custom:lia-card`. Tempo's agent keeps working during the week of
    coexistence. Its history (the table `conversation_turn`: one user, the recent days) can be
    copied once into the memory of the Home Assistant user who talks to Lia (*Settings > People
    > Users*, the user's ID, advanced mode):
    `docker exec -i $(docker ps -qf name=tempo_postgres) psql -U tempo_owner -d tempo -At -c "SELECT json_build_object('role', role, 'content', content, 'created_at', created_at) FROM conversation_turn ORDER BY created_at" | docker exec -i $(docker ps -qf name=tempo_lia) python -m lia.import_history <user ID>`
    (it prints how many messages were added; run twice, it adds nothing). **Rollback**: choose Tempo's agent again in the pipeline; *Update the stack*
    with the former `deploy/stack.yml` and `TEMPO_VERSION` (schema first, step 8); the
    `lia-data` volume and the two secrets can stay or be removed.
15. **coachbox in Lia** (coachbox 0.2.0 and Lia 0.1.1 or later: the coach's sessions and a pass
    on request in the conversation; Lia 0.1.1 says in its reply when coachbox changed something). Run `make_swarm_secrets.py` and `push_secrets.sh`: they add
    `lia_coachbox_token`. *Update the stack* with the new `deploy/stack.yml`, the new
    `COACHBOX_VERSION` and `LIA_VERSION`. Check that `tempo_coachbox` and `tempo_lia` are healthy. **Rollback**:
    the former `deploy/stack.yml`, `COACHBOX_VERSION` and `LIA_VERSION`; coachbox without the secret serves
    nothing.
16. **coachbox in Home Assistant** (coachbox 0.3.0 or later: a persistent notification, in
    French, for each coach plan not imported, with the e-mail and the reason). Run
    `make_swarm_secrets.py` and `push_secrets.sh`: they add `coachbox_ha_token`. *Update the
    stack* with the new `deploy/stack.yml` and `COACHBOX_VERSION` (it publishes port
    `COACHBOX_PORT`, 18002 by default). In HACS, add the custom repository
    `https://github.com/mtx26/coachbox` (category *Integration*), download "coachbox", restart,
    then add the coachbox integration: URL `http://<server IP>:18002`, token =
    `deploy/secrets/swarm/coachbox_ha_token`, "Verify SSL certificate" unchecked. **Rollback**:
    the former `deploy/stack.yml` and `COACHBOX_VERSION`; remove the integration.
17. **Lia 0.1.3** (several conversations per person in Lia's card, Lia presents itself as Lia):
    first *Update the stack* with `LIA_VERSION=0.1.3` and check that `tempo_lia` is healthy (it
    turns each person's messages into a first conversation), then update the Lia integration to
    v0.1.3 in HACS and restart Home Assistant. Tempo 0.16.0 brings the rest: Tempo describes
    its service without presenting itself (before it, Lia may still answer « Tempo »), and its
    notification names the conversation of the request. With it, set Tempo's option « page à
    ouvrir » to the dashboard of Lia's card (for example `/lovelace/lia`): a tap on a change to
    confirm opens its conversation. **Rollback**: the integration v0.1.1 in HACS, then
    `LIA_VERSION=0.1.1` (it reads the same messages as one memory per person; the conversations
    are lost as such).

## Backups

A daily backup (kept 14 days) goes to the `backups` volume; copy it off the node. It contains the
university iCal URL in clear, like the rest of the database: keep copies private. Monthly drill,
from a copy of this repository on the node running the `backup` task:
`docker exec -i <backup container> sh -s < deploy/backup/restore_drill.sh` (restores the latest
dump into a temporary database, compares the counts, then drops it).
