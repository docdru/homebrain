# Home Brain: build plan

Status: **plan agreed, MVP in progress.** The MVP described in section 5 is built in this repository; later phases are still plans.

Last checked against upstream docs: 2026-12-19.

## 1. What we are building

A locally hosted family assistant that:

- **reads** family data: calendars (CalDAV on RustiCal), birthdays from contacts (CardDAV), the shopping list (ShopApp, through its MCP server), and later weather and a few town web pages;
- **keeps its own memory and notes** in its own GitQuire wiki, which the family can read and edit too (todos are plain lists there);
- **keeps its own files** in its own Seafile account, with its library shared with the family;
- **reminds** the family with messages in the group when wiki action items are due, and **notes things** they do not want to forget;
- **talks** through a dedicated Signal number in the family group;
- runs on open-weight models only. The goal is hardware at home, with no cloud AI. Until then it can use an open model at a hosted provider (decided 2026-12-26, because the Mac is often offline).

The brain writes in English, but much of what it reads (letters, school notes, wiki pages) is German. Prompts and evals cover German input.

### Hard requirements

1. **No write access to family data.** The brain writes only to spaces it owns: its wiki, its Seafile library and the family group chat.
2. **The brain holds no credentials.** A gateway holds them all and enforces written access rules.
3. **The brain can reach nothing but the gateway.** No internet, no LAN, no direct path to the model server.
4. **Small and readable.** Plain Python that one person can read in an evening. No agent framework.
5. **Public repo, private home.** No secret, real address, real name or real family data ever enters git history, issues or CI logs. Naming the compatible tools (RustiCal, GitQuire, Seafile, Authelia, Signal, Ollama) is fine.
6. **Portable.** Runs on a 16 GB M4 MacBook Air now and moves to a stronger Linux box later with a one-line config change.

### Out of scope for now

- Email (later, see section 5).
- Writing to real calendars or to wikis and libraries the family owns.
- Free web browsing. Only a fixed list of URLs, later.
- Voice, smart-home control, multi-household use.

## 2. Decisions (2026-12-19)

| Question | Decision |
|---|---|
| Typed gateway API or method-filtering CalDAV proxy | **Typed API.** The gateway speaks CalDAV itself and offers a small JSON API. |
| MVP scope | Group calendars (read), the brain's own GitQuire wiki (write) and shared family wikis (read), its own Seafile library (read and write), Signal, a local model via Ollama. |
| Reminders | Action items with `due:` in the brain's wiki, posted in the group when due. A calendar of its own was built and then dropped on 2026-12-21: the family would not look at it, and GitQuire's action-item view covers the overview. |
| Todos | Plain Markdown task lists (`- [ ] …`) on pages in the brain's wiki. No separate todo app. |
| Signal number | A dedicated second SIM. |
| Language | Briefs in English; German input must be handled. |
| Brief | 07:00 to the family group, time configurable, and also saved as a page in the brain's wiki. |
| Accounts | The brain gets an Authelia account like a family member. See section 4. |
| Docker on the Mac | **OrbStack** (confirmed), with **Colima** as the open-source fallback. Ollama runs natively on the Mac in both cases. |
| Licence | **MPL-2.0**: permissive enough to reuse, no warranty or liability, and changes to the project's own files stay open. |
| Stack names | Fine to name publicly. |

Why OrbStack: it uses the least memory and CPU of the three on Apple silicon, starts in seconds, supports `host.docker.internal` out of the box, and is free for personal use. That matters on a 16 GB machine that also runs the model. Colima is fully open source and works the same way (`colima start --cpu 2 --memory 2`), just with a little more overhead and setup. Docker Desktop works too but uses the most memory and needs a paid licence in larger organisations. None of them can give containers the Apple GPU, which is why Ollama runs natively.

## 3. Architecture

```
                 brain_net (internal, no route out)            egress_net
┌──────────────┐        ┌───────────────────────────┐
│    brain     │  HTTP  │          gateway          │──► RustiCal (CalDAV, read only)
│              ├───────►│  credentials + access     │──► brain's wiki repo on Forgejo (git) ──► GitQuire
│ no secrets   │        │  rules + audit log        │──► Seafile (brain's own library)
│ no internet  │        │                           │──► signal-cli-rest-api ──► Signal
│ SQLite state │        │  typed JSON API only      │──► Ollama (LLM, native on the Mac)
└──────────────┘        └───────────────────────────┘
```

### Services

| Service | What it does | Networks | Holds secrets |
|---|---|---|---|
| `brain` | Scheduler, morning brief, chat commands, its state in SQLite | `brain_net` only (`internal: true`) | none |
| `gateway` | The only door. Typed API, access rules, credentials, audit log, LLM proxy. Listens on `brain_net` only | `brain_net` + `signal_net` + `egress_net` | all |
| `signal` | `bbernhard/signal-cli-rest-api` in `json-rpc` mode with the brain's number | `signal_net`, with the gateway alone | Signal keys (own volume) |
| `ollama` | Model server. Native on the Mac; a Compose service on the later box | host (Mac) or `egress_net` (box) | none |

### Gateway API (MVP)

Read:

- `GET /v1/calendar/events?start=&end=&calendars=`: expanded occurrences (recurrences and time zones resolved by the gateway), with hidden fields removed per calendar
- `GET /v1/birthdays?to=`: names and birthdays from the contacts, nothing else about a person. Without `to`, only address books the family may see; with `to` (a sender id), also that person's own, for their private chat
- `GET /v1/shopping/list`, `GET /v1/shopping/items?q=`: the shopping app's list, and the items the family knows with stock, stores and prices, read only (no write route exists)
- `GET /v1/wiki/pages/{path}`, `GET /v1/wiki/list?prefix=`, `GET /v1/wiki/search?q=`: the brain's own wiki
- `GET /v1/shared-wikis/{id}/pages/{path}`, `…/list`, `…/search`: family wikis shared with the brain's Forgejo user, read only (no write route exists)
- `GET /v1/files/list?dir=`, `GET /v1/files/text?path=`: the brain's own Seafile library; text is extracted from `.txt`, `.md` and `.pdf`
- `GET /v1/messages/inbox?after=`: new messages from allowlisted senders only, with the names of attached files
- `GET /v1/messages/{id}/files/{index}/dates`: the dates in a calendar file attached to one of those messages
- `GET /v1/messages/{id}/files/{index}/text`: the text of a PDF attached to one of those messages
- `GET /v1/messages/{id}/files/{index}/content`: a picture or PDF attached to one of those messages, unopened; `…/links/{index}/content` the same for a linked PDF. No other attachment can be read
- `GET /v1/messages/{id}/links/{index}/text`: the text of a public web page (or PDF) linked in one of those messages. The brain names the link by its position and can't ask for another address. Internal addresses and the machine that runs the family's services are refused, also after a redirect

Write, each limited to brain-owned targets:


- `PUT /v1/wiki/pages/{path}`, `POST /v1/wiki/append/{path}`: only inside the brain's wiki, only `.md`, only under the configured prefixes
- `DELETE /v1/wiki/pages/{path}`: the same pages, and only one that still is as the brain read it; git keeps its history
- `PUT /v1/files/text?path=`: only inside the brain's library, only `.md` and `.txt`, only under the configured folders (default `/Brain/`)
- `POST /v1/messages`: only to the family group or privately to a listed sender, rate limited; one answer per received message is not counted
- `PUT` and `DELETE /v1/messages/{id}/seen`: a 👀 reaction on a received message, no other emoji

Model: `POST /v1/llm/chat/completions`, a pass-through to an OpenAI-compatible API (Ollama, or a hosted provider) with a model allowlist. The gateway adds the provider's API key; the brain never sees it.

Housekeeping: `GET /v1/capabilities` and `GET /healthz`. Every route but the last needs the token that the gateway makes at its first start and shares with the brain.

### Access rules

One YAML file, `config/access.yaml` (git-ignored), with a committed `config/access.example.yaml`. Credentials are files in `secrets/` (git-ignored), mounted only into the gateway, and referenced by name.

- Anything not listed is denied.
- The gateway **refuses to start** if a referenced secret is missing or a writable prefix is unsafe.
- The DAV client for calendars and contacts can only send `PROPFIND`, `REPORT` and `GET`. Read-only holds by construction, not only by rule, because RustiCal has no documented read-only sharing.
- The shopping app's token could change the list, because the app has only one kind. The gateway's client calls only its two reading tools (`get_shopping_list`, `search_items`), and its routes pick the tool, not the model.
- Every request is written to an append-only audit log (time, route, decision, no content).

### The wiki: the brain's own Forgejo user, through git

GitQuire stores each wiki in a git repository on Forgejo and pulls about every 30 seconds, so a push from the gateway shows up in the wiki within a minute. Forgejo signs people in through Authelia, so the brain's Authelia user is also its Forgejo user, and Forgejo permissions decide which wiki repositories it can reach, as for any family member. The gateway clones the brain's own wiki and pushes over HTTPS as that user, with a Forgejo access token limited to the brain's repositories ("Specific repositories", `write:repository`). Family wikis shared with that user (Read in Forgejo) are cloned too, read only: the gateway has no route to write them, and Forgejo refuses the account's writes there anyway. The brain searches them when answering questions (added 2026-12-21). The account has no Forgejo password because it signs in through Authelia, and git needs a password or a token, so the token is its git login. Typed links and properties are plain Markdown and frontmatter, so nothing is lost. If we later want GitQuire's MCP tools (search, views, comments), the same user can create a GitQuire agent token and the gateway can add that behind the same API.

### Brain design

Principle: **code gathers the facts, the model only writes and interprets.**

- **Morning brief**: code fetches today's and tomorrow's events, open todos from the wiki, and new documents in the shared Seafile inbox folder. Each new document is summarised in English by a separate model call that gets no tools and must return a fixed JSON shape (quarantined reading). The model then writes the brief from the other facts, and code puts the summaries below it, marked as not checked. If the model fails, a plain facts-only brief is sent instead. The brief goes to the group and is saved as `Briefs/YYYY-MM-DD.md` in the wiki.
- **Chat**: short commands, parsed by code, in the family group, in English or German: `note: …` / `notiz: …`, `todo: …` / `aufgabe: …`, `todos`, `remind: …` / `erinnere uns: …`, `reminders`, `cancel reminder N`, `brief`, `help`.
- **Reminders**: action items in the brain's wiki (`- [ ] order the gift (Alex) due: 2026-12-26 at: 09:00` on `Notes/Reminders.md`), which GitQuire lists by due date and the family can edit or tick off. Every minute the brain posts open items on that page that are due, once each, with catch-up after sleep. For `remind: …`, the model only reads the title, date and time out of that one message; code checks them (not in the past, at most a year ahead) and writes the line, and the reply states the date so a misreading is caught at once. A message addressed to the brain by name gets an answer written from a facts block (next 7 days, open todos). Reminders, notes and todos can also be asked for in free wording, see the next point.
- **Free wording**: a message said to the brain that is no short command goes through one small model call (`understand.py`). It sees the message, facts from code (is a list waiting, was something shared) and what family members wrote just before, but no documents, titles, wiki lines or earlier answers. It picks up to three things from a closed list. Code (`wishes.py`) then checks and does them: text is saved only if it is in the message exactly like that, new notes, todos and reminders at once, everything that changes or removes something and every fact only after a yes from the same person in the same chat. What the yes does is worked out before the question, without the model. `undo` takes back what one message did, for 30 minutes, if nobody has edited the page since. When something that is already there is meant (an entry, a set, a document, or lines of a list the brain showed), a second narrow call sees the titles and returns only numbers, fixed choices and new values. Code changes only those lines (`entries.py`, `listreplies.py`). Ticking off, important or optional, and a reminder on a date are done at once if the words clearly name one entry and no other; code checks that. An open deadline that is made important goes on the todo list. If the model gives no usable answer, the brain says so and guesses nothing. Group messages that are not said to the brain never get this step, so they change nothing.
- **Todos with a last day** can be done earlier, so they are posted a week before and the evening before instead of on the day, and are in the brief during their last week. If one is still open afterwards, the brain asks once. `done <name>` and `drop <name>` tick it off or cancel it, with `undo`.
- **Answering without the name**: `answer all` in the group makes the brain answer every message that is not for someone else; `answer by name` (the default) turns that off. Code decides the clear cases from Signal's mention and reply data, names, and who was just asked something. For the rest, the model answers or says SKIP in the same call, so it costs no extra one.
- **Dates from shared files**: a family member shares a calendar file (`.ics`) in Signal, in the group or 1:1. The gateway reads it and writes repeats out as single dates; the brain shows them and saves them only when the same person answers `save dates` (or yes). Each set is a wiki page in `Notes/Dates/` with one editable line per date, not action items, so passed dates don't pile up as todos, and nothing goes into a family calendar. The brief shows the ones for today and tomorrow, questions get the coming ones, and those with a reminder in the file are posted in the group at that time. Sharing a file again replaces the days it covers and keeps the others. The model never sees the file.
- **Todos and dates from PDFs, photos and web pages**: the gateway turns the PDF or page into text, and the model lists the todos and dates in it, in a call with no tools and a fixed JSON shape. Code checks the list (real dates, not passed, no markup or mentions) and shows it with numbers; `save all` or `save 1 3` from the same person writes the todos to the todo page and the dates to the wiki. Each line has its kind: no sign for important, 💡 for optional (stays out of the brief, only in answers), ⏳ for an open deadline, the last day to register for something the family can choose. Four or more dates from one document go to a page of their own, with the name shown first; fewer go to `Notes/Dates/Important`, `Optional` (`brief: no` in its frontmatter) or `Deadlines`. A deadline is a date until someone wants the offer (`want 2`, `want ski camp`); then it is a todo too and its line gets a ☑. The brief mentions an open one 14 and 3 days before. The model suggests which; the family can say it when sharing or saving. In the group, the brain reads a PDF or link only when asked. The text in photos and scans is first copied out by a separate model that can see (`BRAIN_IMAGE_MODEL`), which does nothing else. The brain prepares the pictures, not the gateway, because that takes large native libraries and the brain has no secrets.
- **Named sets of dates from a list**: "make a dates file called X" with a pasted list, or from a PDF, photo or link, makes a set like one from a calendar file. A short check in code finds messages that could be such a request; the model decides whether it is one, and the name. A second call copies out the entries (long texts in parts), with no tools and a fixed JSON shape. Code checks them, names what it left out (done, over, unclear), and lists dates in the text that the model did not return. Nothing is saved before `save dates`.
- **Changing saved dates**: `merge dates A into B` shows what B would be and waits for a yes from the same person in the same chat; `add dates to B` puts dates that were just shown into a set. Both only add lines: the only change to an existing one is a reminder that the same date brings along. A set with dates from more than one place lists them in `merged:` at its top, and a calendar file shared again then only adds to it. The gateway writes such a change only if the page still is what the brain read. `undo` puts the pages back for 30 minutes, unless someone has edited them since. In free wording, the model also sees the entries of the sets the family names and proposes what they become (joined, reworded, moved to another day, left out); code uses only entries that exist, each once, takes times, reminders, notes and kinds from the old ones, and shows every changed line before a yes (`rework.py`).
- **Scheduler**: a small loop with persisted "last run" dates. A laptop sleeps, so a missed brief runs once on wake (until a configurable cut-off) instead of being skipped or repeated.
- **Birthdays**: code works out the next date and the age, and posts one message a week before and on the day, to the group for shared contacts and privately for someone's own. Private birthdays never reach the brief, because it is composed only from what the group may see.
- **Shopping list** (added 2026-12-27): `shopping list` prints it without the model. Questions get the open list, details of the items they name, and, when they are about shopping, the stock of everything tracked. The provider of a hosted model sees these too.
- **LLM client**: about 50 lines over the OpenAI-compatible API through the gateway. No LangChain.

### Untrusted content

Calendar invitations, wiki pages, documents and chat messages can contain text written to steer the model. Defences:

1. **Capability limits** (the main one): whatever the model is tricked into, the brain can only post to the family group and write to its own wiki and library. It cannot fetch a URL of its choosing: the gateway opens only links from a family member's own message.
2. **The model only picks from a closed list, from a family member's own words. Code checks and carries it out.** That call sees no document, title, wiki line or earlier answer, so text from outside can't choose what happens. Adding something can be undone, everything else needs a yes that code reads. For a set of dates, the model also decides its name and which shared document is meant; that only leads to a list the family sees, and saving it takes their `save dates`. The exception is `BRAIN_FREE_STEPS` (off by default; `private` for private chats, `all` also for the group, where it asks before every change if the message was not said to the brain): there the model reads and edits the brain's own pages in steps, so text on a page could mislead it. It can still write nothing but those pages, code writes the report from the real difference, a second call compares it with the request, and `undo` takes it back.
3. **Quarantined reading**: documents are summarised in a call with no tools and a fixed JSON output.
4. **Sender allowlist**: messages from anyone outside the family are dropped at the gateway.

### Mac now, bigger box later

- `compose.yaml` holds `gateway`, `brain` and `signal`. On the Mac, Ollama runs natively and the gateway reaches it at `host.docker.internal:11434`.
- The images come from the release workflow, signed. `compose.build.yaml` builds them from the checkout instead, for development and on the Mac.
- `compose.gpu.yaml` adds an `ollama` service with GPU access for the later Linux box. The switch is one line in `.env`: `COMPOSE_FILE=compose.yaml:compose.gpu.yaml`.

Memory on the 16 GB Air: about 11 GB is usable for a model. Plan for an 8–9B model at Q4 (5.5–7 GB), context capped at 8–16k tokens, the Docker VM limited to about 2 GB. Candidates to compare on our own eval set, including German documents: Qwen 3.5 9B, Gemma 4 12B, Ornith 1.0 9B.

## 4. Accounts and Authelia

The brain gets its own Authelia user, like a family member, and the family shares things with it or not.

**2FA.** Do not give the brain a TOTP secret. A TOTP secret stored next to the password on the same machine is a second copy of the same secret, not a second factor, so it adds no protection. Use instead:

- an Authelia access-control rule with `subject: user:homebrain` and `policy: one_factor`, placed above the general `two_factor` rules, limited to the domains the brain needs;
- a long random password (at least 32 random characters) stored only in `secrets/`;
- Authelia's regulation (ban after failed attempts) stays on for this user as for everyone.

**What works behind Authelia forward auth** (checked 2026-12-19):

| Service | Behind forward auth? | What the gateway does |
|---|---|---|
| RustiCal (CalDAV) | DAV clients, phones included, cannot complete a forward-auth login, so DAV paths are normally not behind it | Basic auth with an **app token** RustiCal issues to the brain's account (it signs in to RustiCal through Authelia via OIDC once to create it) |
| Seafile API | Seafile's desktop and mobile clients cannot send extra headers and fail behind forward auth (open feature request on the Seafile forum). The web API (`/api2/`, `/api/v2.1/`, `/seafhttp/`) needs either a bypass rule or header auth at Authelia | Seafile's **own login** (`/api2/auth-token/`) with the brain's Seafile username and password. If the brain's Seafile account was created through Authelia OIDC, set a Seafile password for it once in the admin panel |
| GitQuire (Forgejo) | GitQuire signs people in through Forgejo, and Forgejo through Authelia (OIDC). Git over HTTPS does not go through the login page | Git push as the brain's **own Forgejo user** (created by its first Authelia sign-in), with an access token limited to its wiki repository |
| Signal | not a web service | none |

**Optional: let the gateway pass Authelia itself.** Authelia's authz endpoints can accept credentials in a header. Configure the endpoint with the `HeaderProxyAuthorization` strategy (reads `Proxy-Authorization`) ahead of `CookieSession`, and set `authelia.credential` in `access.yaml`. The gateway then sends the brain's Authelia user and password in `Proxy-Authorization` to every service marked `behind_authelia: true`, while the service's own credentials stay in `Authorization`. Do not use the default `HeaderAuthorization` strategy for these hosts: it reads the same `Authorization` header that Seafile tokens and DAV app tokens use. Header logins only satisfy `one_factor`, which matches the rule above. If you prefer not to change the endpoint, bypass rules for the API paths work too, because the services check their own credentials there.

## 5. Phases

### MVP (this pull request)

- Repo skeleton, `.gitignore`, CI (ruff, tests, gitleaks, `docker compose config`, isolation test), Dependabot, `SECURITY.md`.
- Gateway: config and secrets loading, audit log, read-only CalDAV with recurrence expansion, wiki over git as the brain's Forgejo user, Seafile library, Signal send and receive with allowlists and a daily cap, LLM proxy with a model allowlist.
- Brain: morning brief (configurable time, catch-up after sleep), wiki page per brief, chat commands, notes, todos and reminders in the wiki with messages when due, document summaries from the Seafile inbox folder.
- Docs: `docs/setup-mac.md`, `docs/setup-signal.md`, `docs/setup-accounts.md`.
- Tests use fake upstreams (HTTP mocks and a local bare git repo); no real data and no real model in CI.
- Done when: CI is green, and on the Mac the family group gets a brief at 07:00 and can add notes and todos.

### Next

1. **Reminders from documents**: when a summarised letter has a due date, the brief offers a reminder and a family member confirms it with one reply, so untrusted text never adds reminders by itself.
2. **More free wording**: requests said to the brain work (see Chat), tested with `brain check-understanding` on several hundred invented messages; a new model or a changed prompt must pass it first. Next is deciding with the same call whether a group message is for the brain, first for a week beside today's rule.
3. **Weather** (Open-Meteo, location in private config) and **town pages** (fixed URL list, change detection).
4. **Changing the shopping list** (add, mark as bought) from Signal, as commands parsed by code, if the family wants it.
5. **Email**: a separate mailbox for the brain that the family forwards to, treated as untrusted input.
6. **Dedicated hardware**: `compose.gpu.yaml`, a larger model chosen with the same evals, host firewall, backups of the brain's SQLite and Signal volumes.

## 6. Repository layout

```
homebrain/
├── PLAN.md  README.md  SECURITY.md  LICENSE
├── compose.yaml  compose.gpu.yaml  compose.build.yaml  compose.signal-setup.yaml  compose.ci.yaml
├── .env.example
├── config/access.example.yaml
├── secrets/                  # git-ignored except README.md
├── contracts/                # shared pydantic models for the gateway API
├── gateway/                  # FastAPI app, policy, audit, connectors/{caldav,wiki,seafile,signal,llm}
├── brain/                    # scheduler, gateway client, llm, brief, chat, store
├── docs/
└── .github/                  # CI, Dependabot
```

Stack: Python 3.13, `uv` workspace, FastAPI + `httpx`, `icalendar` + `recurring-ical-events`, `pypdf`, `pydantic`, SQLite, `pytest`, `ruff`. Containers run as non-root with read-only root filesystems and dropped capabilities.

## 7. Public-repo hygiene

- Secret scanning and push protection are on.
- `.gitignore` covers `.env`, `secrets/*`, `config/access.yaml`, databases and logs.
- `gitleaks` runs in CI over the full history. CI needs no secrets; workflows get `permissions: contents: read`.
- Fixtures use an invented family and `example.org` addresses.
- Dependabot for Python, Docker images and Actions. The Signal image must stay current, because Signal retires old clients after a few months.

## 8. Threats and answers

| Threat | Answer |
|---|---|
| Brain or model is tricked into changing family data | No route to family data exists except reads (calendars, birthdays, shared wikis); the DAV client cannot send writes |
| Brain floods the group with reminders | Each due item is posted once; messages have a daily cap at the gateway, apart from one answer per received message |
| Brain is tricked into leaking data | No outbound path except the family group and its own wiki and library, which the family already sees |
| A shared calendar file is hostile or broken | Only from listed senders; size, entries and repeat rules are limited; the gateway passes on only titles, dates and places; markup and mentions are removed; saved only after the sender confirms |
| Stranger messages the brain | Sender allowlist at the gateway; unknown senders dropped and logged |
| Brain's Authelia password leaks | One-factor rule limited to the brain's user and domains; services the brain does not need stay two-factor; password can be rotated in one file |
| Secret lands in the public repo | Git-ignore, gitleaks in CI, push protection |
| Model writes something wrong in a brief | Facts come from code; the facts are saved with the brief in the wiki so the family can check |
| A hosted model provider reads or keeps what it is sent | Only with a hosted model, which is a choice in `access.yaml`. The provider sees calendar entries, notes and documents used for an answer, and its promise not to keep them cannot be checked. Local Ollama avoids it |
| Laptop asleep at brief time | Catch-up on wake until the cut-off, otherwise skipped |

## 9. Still open

Nothing at the moment.

## 10. Sources checked

- RustiCal README (app tokens, OIDC, group sharing): https://github.com/lennart-k/rustical/
- GitQuire DEPLOY.md and docs (sign-in via GitHub/Forgejo, agent tokens, repository sync): https://github.com/docdru/GitQuire/
- Authelia authz endpoint strategies: https://www.authelia.com/configuration/miscellaneous/server-endpoints-authz/ and https://www.authelia.com/reference/guides/proxy-authorization/
- Seafile clients behind forward auth: https://forum.seafile.com/t/allow-custom-http-headers-in-seafile-client-and-syncing-client/23999
- Authelia trusted-header SSO for Seafile: https://www.authelia.com/integration/trusted-header-sso/seafile/
- signal-cli-rest-api: https://github.com/bbernhard/signal-cli-rest-api
- Ollama OpenAI compatibility: https://docs.ollama.com/api/openai-compatibility
