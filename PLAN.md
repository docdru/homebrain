# Home Brain: build plan

Status: **draft for review**. Nothing is implemented yet. Comment on this file or tell me what to change, and I will revise before any code is written.

Last checked against upstream docs: 2026-12-04.

## 1. What we are building

A locally hosted family assistant that:

- **reads** family data: calendars and contacts (CalDAV/CardDAV on RustiCal), the self-built shopping list, todos, the family wiki (GitQuire), weather and a few town web pages;
- **reminds** the family and **notes things** they do not want to forget;
- **talks** through a dedicated Signal account in a family group (email later);
- runs on open-weight models on hardware at home, with no cloud AI.

### Hard requirements

1. **No write access to family data.** The brain can write only to spaces it owns (its suggestions calendar, its own notes, the family chat).
2. **The brain holds no credentials.** A gateway holds them all and enforces written access rules.
3. **The brain can reach nothing but the gateway.** No internet, no LAN, no direct path to the model server.
4. **Small and readable.** Plain Python that one person can read in an evening. No agent framework.
5. **Public repo, private home.** No secret, real address, real name or real family data ever enters git history, issues or CI logs.
6. **Portable.** Runs on a 16 GB M4 MacBook Air now and moves to a stronger Linux box later with a one-line config change.

### Out of scope for now

- Writing to real calendars, contacts, lists or the wiki pages the family owns.
- Reading personal inboxes. Email, when it comes, is a separate mailbox the family forwards to.
- Free web browsing. Only a fixed list of URLs.
- Voice, smart-home control, multi-household use.

## 2. Architecture

```
                 internal network (no route out)            egress network
┌──────────────┐        ┌───────────────────────────┐
│    brain     │  HTTP  │          gateway          │──► RustiCal (CalDAV/CardDAV)
│              ├───────►│  credentials + access     │──► shopping list / todo app
│ no secrets   │        │  rules + audit log        │──► weather, allowlisted URLs
│ no internet  │        │                           │──► wiki mirror (read-only git)
│ SQLite state │        │  typed JSON API only      │──► signal-cli-rest-api ──► Signal
└──────────────┘        │                           │──► Ollama (LLM)
                        └───────────────────────────┘
```

### Services

| Service | What it does | Networks | Holds secrets |
|---|---|---|---|
| `brain` | Scheduler, jobs, chat handling, its own notes and reminders in SQLite | `brain_net` only (`internal: true`) | none |
| `gateway` | The only door. Typed API, access rules, credentials, audit log, LLM proxy | `brain_net` + `egress_net` | all |
| `signal` | `bbernhard/signal-cli-rest-api` with the brain's dedicated number | `egress_net` | Signal keys (own volume) |
| `ollama` | Model server. Native on the Mac; a Compose service on the later box | host (Mac) or `egress_net` (box) | none |
| dev only: `fake-dav`, `fake-apps`, `fake-llm` | Fixture servers with invented data for tests and CI | `egress_net` | none |

### Key decision: the gateway speaks a small typed API, not raw CalDAV

The earlier idea was a proxy that filters HTTP methods (allow `PROPFIND`/`REPORT`/`GET`, block the rest). I propose something stricter: the gateway does the CalDAV/CardDAV talking itself and offers the brain a small JSON API.

Why this is better:

- **Default deny.** Only endpoints we wrote exist. A method filter must anticipate every dangerous request; a typed API has nothing to anticipate.
- **Data minimisation.** Rules can strip fields (for example drop event descriptions or attendee emails for some calendars) before the brain or the model ever see them.
- **Swappable brain.** The gateway API is the stable contract. OpenClaw or anything else can replace our brain later by using the same API (we can add a thin MCP facade over it at that point).
- **Testable.** "The brain cannot write to family data" becomes a set of plain tests on one small service.

Cost: the brain cannot use off-the-shelf CalDAV libraries directly. That is acceptable because the gateway does that part.

### Gateway API (first version)

Read:

- `GET /v1/calendar/events?from=&to=&calendars=`: expanded occurrences (recurrences resolved by the gateway)
- `GET /v1/contacts/birthdays?from=&to=`
- `GET /v1/todos`, `GET /v1/shopping/items`
- `GET /v1/weather?days=`
- `GET /v1/web/pages/{id}`: extracted text of an allowlisted page, by id, never by URL
- `GET /v1/wiki/search?q=`, `GET /v1/wiki/pages/{path}`
- `GET /v1/messages/inbox`: new messages from allowlisted senders only

Write, each one limited to brain-owned targets:

- `POST|PUT|DELETE /v1/suggestions/events`: only inside the brain's own suggestions calendar
- `POST /v1/messages`: only to allowlisted recipients (the family group), rate limited

Model:

- `POST /v1/llm/chat/completions`: pass-through to Ollama's OpenAI-compatible API, with a model allowlist

Housekeeping: `GET /v1/capabilities` (what the current rules allow, so the brain can adapt), `GET /healthz`.

### Access rules

A single YAML file, `config/access.yaml`, git-ignored, with a committed `config/access.example.yaml`. Sketch:

```yaml
calendars:
  - id: family
    url: ${RUSTICAL_URL}/caldav/principal/family/shared
    credential: rustical_reader        # a name, never a value
    access: read
    hide_fields: [attendees, description]
  - id: brain-suggestions
    credential: rustical_brain
    access: read_write
    owner: brain                       # read_write is refused unless owner is brain

contacts:
  - id: family-book
    credential: rustical_reader
    access: read
    fields: [name, birthday]           # nothing else leaves the gateway

messaging:
  signal:
    recipients: [group:family]
    senders:    [member:a, member:b]   # resolved to numbers from secrets
    max_per_day: 30

web:
  pages:
    - id: town-news
      url: ${TOWN_NEWS_URL}

llm:
  url: ${OLLAMA_URL}
  models: [${BRIEF_MODEL}]
```

Rules for the rules:

- Anything not listed is denied.
- The gateway **refuses to start** if a `read_write` rule points at something not marked `owner: brain`, or if a referenced secret is missing.
- Credentials live in `secrets/` (git-ignored) and are mounted only into the gateway.
- Inside the gateway, upstream DAV calls go through one small client class that can only send `OPTIONS`, `PROPFIND`, `REPORT` and `GET`. A second, separate client for the suggestions calendar is bound to that one collection URL. So read-only holds twice: by rule and by construction.
- Every request is written to an append-only audit log (who, what, which rule, allowed or denied; no content by default).

RustiCal does not document read-only sharing (checked again today; the README only lists "group-based sharing"). So the reader credential is technically write-capable upstream, and the gateway is what makes it read-only. That is the reason for the "twice" above. If RustiCal gains read-only members later, we switch the credential and get a third layer for free.

### Brain design

Principle from the earlier chat: **code gathers the facts, the model only writes and interprets.**

- **Jobs** are fixed pipelines: fetch data through the gateway, build a compact facts block, ask the model for the text, validate, send. First jobs: morning brief, weekly preview, birthday heads-up.
- **Chat** handles messages in the family group. A cheap intent step sorts each message into a few kinds (`note this`, `remind us`, `question about schedule`, `other`). Each kind has its own tiny tool set. A small model never chooses from more than three or four tools.
- **Notes and reminders** live in the brain's own SQLite file (on a volume). Reminders are also mirrored into the suggestions calendar so they show up on phones.
- **LLM client**: about 100 lines over the OpenAI-compatible API, with JSON-schema structured output and one retry on invalid output. No LangChain or similar.
- **Scheduler**: a small in-process loop with a persisted "last run" table. A laptop sleeps, so missed jobs run once on wake rather than being skipped or repeated.
- **Dedupe**: a sent-log so no reminder goes out twice.

### Untrusted content

Wiki pages, web pages, forwarded emails and even calendar invitations can contain text written to steer the model. Defences, in order of importance:

1. **Capability limits** (the main one): whatever the model is tricked into, the brain can only send a message to the family group or add a suggestion. It cannot fetch a URL of its choosing, so it cannot leak data outward.
2. **Quarantined reading**: a model call that reads untrusted text gets no tools and must return a fixed JSON shape. Only the validated fields flow on.
3. **Sender allowlist**: inbound messages from anyone outside the family are dropped at the gateway.
4. **A red-team set** in the eval suite (section 6) with injected instructions, run on every model change.

### Mac now, bigger box later

- `compose.yaml` holds `gateway`, `brain`, `signal`. On the Mac, Ollama runs natively (Docker on macOS cannot use the Apple GPU) and the gateway reaches it at `host.docker.internal:11434`.
- `compose.gpu.yaml` adds the `ollama` service with GPU access and points the gateway at it.
- The switch is one line in `.env`: `COMPOSE_FILE=compose.yaml:compose.gpu.yaml`.
- The brain never talks to Ollama directly on either machine, so nothing in the brain changes.

Memory budget on the 16 GB Air: about 11 GB is usable for a model. Plan for a 8–9B model at Q4 (5.5–7 GB), context capped at 8–16k tokens, Docker VM limited to about 2 GB, and `signal` in `json-rpc-native` mode to avoid a resident JVM. Candidates to compare with our own eval set (rankings move monthly, so we measure rather than trust a list): Qwen 3.5 9B, Ornith 1.0 9B, LFM2.5 8B-A1B, Gemma 4 12B.

## 3. Repository layout

```
homebrain/
├── PLAN.md  README.md  SECURITY.md  LICENSE
├── compose.yaml            # gateway, brain, signal
├── compose.gpu.yaml        # adds ollama for the later box
├── compose.dev.yaml        # fake-dav, fake-apps, fake-llm
├── .env.example
├── config/
│   └── access.example.yaml
├── secrets/                # git-ignored, only .gitkeep and README committed
├── gateway/
│   ├── Dockerfile  pyproject.toml
│   ├── src/gateway/        # app, policy, audit, connectors/{dav,shopping,weather,web,wiki,signal,llm}
│   └── tests/
├── brain/
│   ├── Dockerfile  pyproject.toml
│   ├── src/brain/          # cli, scheduler, gateway_client, llm, jobs/, chat/, store
│   └── tests/
├── contracts/              # shared pydantic models for the gateway API
├── fixtures/               # invented family: .ics, .vcf, pages, messages
├── evals/                  # prompt cases + runner (fake data only)
├── docs/                   # setup-mac.md, setup-signal.md, threat-model.md, going-live.md
└── .github/                # workflows, dependabot.yml
```

Stack: Python 3.13, `uv`, FastAPI + `httpx` for the gateway, `icalendar` + `recurring-ical-events` + `vobject` for DAV data, `pydantic` for config and contracts, SQLite, `pytest`, `ruff`, `pyright`. Containers run as non-root with read-only root filesystems and dropped capabilities.

## 4. Public-repo hygiene

Already on (verified via the GitHub API today): secret scanning and push protection.

To add in Phase 0:

- `.gitignore` covering `.env`, `secrets/*`, `config/access.yaml`, `*.sqlite`, logs, any `local/` folder.
- `pre-commit` with `gitleaks`, plus a custom hook that rejects commits containing the ignored paths or anything matching a private-patterns file kept outside the repo (real domain, town name, family names).
- `gitleaks` in CI over the full history.
- Fixtures use an invented family, `example.org` addresses and Signal numbers from a clearly fake range.
- CI needs no secrets at all. Workflows get `permissions: contents: read`, actions are pinned by commit SHA, and no workflow uses `pull_request_target`.
- Dependabot for Python, Docker images and Actions. The Signal image in particular must stay current, because Signal retires old clients after a few months.
- `SECURITY.md` and a short "what never goes in an issue" note in the README.
- Evals against **real** data are run locally only; their outputs stay in a git-ignored folder.

One thing to be aware of: this plan names the software the family runs (RustiCal, GitQuire, Proton, Seafile). That is public once merged. Say so if you would rather keep the stack generic in the repo.

## 5. Phases

Each phase is one or a few small pull requests, with CI green before merge. Phases 0–3 use only fake data and need nothing from the real household.

### Phase 0: skeleton and safety rails

- Repo layout, `.gitignore`, pre-commit, CI (lint, types, tests, gitleaks, `docker compose config`), Dependabot, README, SECURITY.md, licence.
- Compose files with stub services and the two networks.
- **Isolation test** in CI: from inside the `brain` container, reaching the internet, `fake-dav`, `signal` and `ollama` directly must all fail; reaching the gateway must work.
- Done when: `docker compose up` starts stubs on the Mac and in CI, and the isolation test passes.

### Phase 1: gateway with read-only calendar and contacts

- Config loading and validation, policy engine, audit log, secrets handling.
- DAV connector with the read-only client; events (with recurrence expansion and time zones) and birthdays.
- `fake-dav` seeded from fixtures. Prefer running RustiCal itself here so tests match the real server; fall back to Radicale if seeding it is awkward.
- Policy tests: every write route to a non-brain target is refused; unknown calendars are refused; hidden fields never appear; startup fails on unsafe config.
- Done when: `curl` against the gateway returns the fixture family's week, and the policy test suite passes.

### Phase 2: brain core and the first brief, on the command line

- Gateway client, LLM client (through the gateway's LLM route), SQLite store, scheduler with catch-up.
- Weather connector (Open-Meteo, no account needed; the location sits in private config).
- `brain brief today` and `brain brief week` print to the terminal. No messaging yet.
- `fake-llm` for CI (deterministic canned answers); real Ollama on the Mac.
- Eval set v1: 20–30 cases on fixture data, including injection attempts. A runner compares models on correctness, format validity and speed.
- Done when: the brief for the fixture family reads well with a 8–9B model on the Air, and we have picked a starting model from eval results.

### Phase 3: Signal, notes, reminders, suggestions calendar

- `signal` service, gateway messaging connector with sender and recipient allowlists and rate limit. Setup guide for registering the dedicated number.
- Briefs go to the group on schedule.
- Inbound chat: "note that…", "remind us on Friday to…", "what's on tomorrow?".
- Suggestions calendar writes through the gateway, mirrored from reminders.
- Tests use a fake Signal API; one manual end-to-end check with a real test group.
- Done when: a test group gets the morning brief and can add and list notes and reminders.

### Phase 4: go live on the Mac with real data

- `docs/going-live.md`: create the RustiCal `brain` user and reader credential, write the real `access.yaml`, subscribe phones to the suggestions calendar, add the brain to the family group.
- This is mostly hands-on for the owner, with all real values kept outside git.
- Two weeks of daily use. Collect what was wrong or missing, as fixture-style cases (anonymised) for the eval set.
- Done when: the family has used it for two weeks and we have a prioritised list of fixes.

### Phase 5: more sources

In this order, each a small PR:

1. **Shopping list and todos** (needs the API details, see open questions).
2. **Town pages**: fixed URL list, text extraction, change detection so only changes reach the model. iCal feeds (waste collection, events) are parsed directly with no model involved.
3. **Wiki (GitQuire)**: the gateway keeps a read-only git mirror of the wiki repo using a read-only deploy key, and serves search over the Markdown files. GitQuire's own agent tokens are not used for reading because every documented token can also edit. Notes the brain wants to share go to its own space, not into family pages.

### Phase 6: email and files

- **Email**: a separate Proton account for the brain with its own address, reached through Proton Bridge inside the gateway's side of the network. The family forwards mail to it. Treated as untrusted input with quarantined reading.
- **Seafile**: the brain's own account and library, shared with the family, for filing forwarded attachments.
- Both wait until Phases 1–5 have proven useful.

### Phase 7: move to dedicated hardware

- Switch `COMPOSE_FILE` to include `compose.gpu.yaml`, pick a larger model using the same eval set.
- Host hardening: firewall or VLAN so the box reaches only the listed hosts, automatic start, encrypted backups of the brain's SQLite and Signal volumes, update routine.
- Done when: the Air is no longer needed and a restore from backup has been tested once.

## 6. Testing

| Layer | What | Where |
|---|---|---|
| Unit | Policy engine, DAV parsing, recurrence, brief assembly, intent routing | CI |
| Contract | Brain's gateway client against the shared contract models | CI |
| Integration | Full Compose stack with fake servers and `fake-llm` | CI |
| Isolation | Brain cannot reach anything but the gateway | CI |
| Security | Write attempts refused, unsafe config refused, injected text does not cause actions | CI |
| Model evals | Quality and reliability per model, fixture data | Mac, on demand |
| Private evals | Same runner on real data | Mac only, never committed |

CI runs on GitHub Actions (free for a public repo) and stays under a few minutes because no real model runs there.

## 7. Threats and answers

| Threat | Answer |
|---|---|
| Brain or model is tricked into changing family data | No write route exists; read-only DAV client; policy tests |
| Brain is tricked into leaking data | No outbound path except messages to the family group; URLs are fixed ids |
| Stranger messages the brain | Sender allowlist at the gateway; unknown senders dropped and logged |
| Secret lands in the public repo | Git-ignore, pre-commit, gitleaks in CI, push protection |
| Compromised dependency in the brain | Brain has no secrets and no network; gateway dependencies kept minimal and pinned |
| Compromised gateway | The serious case. Kept small, few dependencies, non-root, read-only filesystem; upstream credentials are dedicated low-privilege accounts that can be revoked |
| Model writes something wrong in a brief | Facts come from code, not the model; briefs cite source items; family can check the calendar |
| Laptop asleep at brief time | Catch-up on wake, with a "late" note |

## 8. Open questions for the owner

1. **Shopping list and todo apps**: what API do they offer (REST, DAV, database), and can they issue a read-only token? Are todos CalDAV tasks in RustiCal or a separate app?
2. **Language**: which language should briefs be in? Small models are weaker outside English, so this affects model choice and the eval set.
3. **Signal number**: is there a spare SIM or landline number for the brain's account?
4. **Docker on the Mac**: OrbStack, Docker Desktop or Colima? (I would test `host.docker.internal` reaching native Ollama on whichever you use in Phase 0.)
5. **Licence** for the public repo: MIT, AGPL, or none yet?
6. **Stack names in the repo**: fine to mention RustiCal, GitQuire, Proton and Seafile publicly, or keep it generic?
7. **Brief schedule**: what times, and one group message or per-person messages?
8. **Typed gateway API vs method-filtering proxy** (section 2): agree with the typed API?

## 9. Sources checked

- RustiCal README: https://github.com/lennart-k/rustical/
- GitQuire README and DEPLOY.md: https://github.com/docdru/GitQuire/
- signal-cli-rest-api: https://github.com/bbernhard/signal-cli-rest-api
- 16 GB Mac model sizing (updated 2026-10-22): https://modelfit.io/blog/best-llm-for-16gb-mac/
- Ollama OpenAI compatibility: https://docs.ollama.com/api/openai-compatibility
