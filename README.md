<p align="center">
  <img src="docs/img/hausgeist.jpg" alt="Hausgeist: a friendly ghost with a lantern in a house doorway" width="320">
</p>

# homebrain

A privacy-focused, locally hosted family assistant. It reads the family's group calendars,
the birthdays in its contacts and the list in its shopping app,
keeps its own notes, todos and reminders in its own GitQuire wiki, reads (never writes) the
family wikis you share with it, files documents in its own Seafile library, and talks to the
family in a Signal group. An open-weight model writes the words, running locally in Ollama or, if
you choose, at a hosted provider; code gathers the facts.

Every morning (07:00 by default) it sends a brief to the family group and saves it as a wiki
page. In the group, family members can write:

| Message | What happens |
|---|---|
| `Brain, …` and anything in your own words, such as "write down that …", "put … on the list", "remind us on Friday to …", "delete the reminder about …", "merge … with …", "the ski camp is on the 14th", "milk money is done", or "only the dentist, and remind us" after a list | does it. New notes, todos and reminders are saved at once and shown; before it changes or removes something, or learns a fact, it asks. `undo` takes the last thing back for half an hour. The short forms below always work, also when the model does not |
| `note: …` / `notiz: …` | appended to `Notes/Inbox` in the brain's wiki, with its line breaks; if it is a list of dates, the brain also offers to keep them as a set |
| `todo: …` / `aufgabe: …` | added as `- [ ] …` to `Todos/Family` |
| `todos` / `aufgaben` | lists open todos |
| `my todos` / `meine aufgaben` | lists the open todos assigned to you (by @mention) |
| `want 1 2` / `want ski camp` | puts a registration deadline on the todo list; the others are only mentioned in the brief, 14 and 3 days before |
| `done ski camp` / `drop ski camp` | ticks off or cancels a todo; one with a due date is posted a week before and the evening before |
| `remind: Friday 9:00 order the gift` / `erinnere uns: …` | adds an action item with `due:` to `Notes/Reminders`, posted in the group at that time |
| `reminders` / `erinnerungen`, `cancel reminder 2` | lists upcoming reminders, removes one |
| `birthdays` / `geburtstage` | lists the next birthdays from the contacts; they are also posted a week before and on the day |
| a calendar file (`.ics`) shared with it | shows the dates in it, and keeps them in `Notes/Dates` in the brain's wiki once you answer `save dates` / `termine speichern` |
| a PDF, a photo of a letter or a link to a web page, with `Brain, check this for todos and dates` | lists the todos and dates in it; `save all`, `save 1 3` or `save with reminders` puts the todos in `Todos/Family` and the dates in `Notes/Dates/`; four or more dates get a page of their own, named after the document, and each line has a sign for its kind: important, 💡 optional or ⏳ registration deadline. Asked only for dates, it lists deadlines as dates too, and `save all as dates` does that afterwards |
| `Brain, make a dates file called Swimming club:` with a list below it in the same message, or `Brain, make a dates file from this PDF` (photo, link) | shows the dates in it, and keeps them as a set of their own in `Notes/Dates` once you answer `save dates`; `save with reminders` also posts a message the evening before each one |
| `add dates to School dates`, `merge dates Swimming into School dates`, `undo` | puts the dates it just showed into a saved set, or two sets together (it shows the result and asks first), and takes back the last thing it saved or changed for you, for half an hour |
| `dates` / `termine`, `forget dates <name>` | lists the saved sets of dates, removes one |
| `shopping list` / `einkaufsliste` | what is still to buy, from the family's shopping app (read only) |
| `brief` | today's brief again |
| `Brain, <question>` | an answer from the calendar, birthdays, todos, notes, the wikis, and the shopping app's list, stock and prices |
| `changelog` / `änderungsprotokoll` | what is new in the brain itself, from [its change log](brain/src/brain/CHANGELOG.md) |
| `answer all` / `antworte immer` | it answers without its name, except when you write to each other |
| `answer by name` / `antworte nur mit Namen` | back to answering only when addressed (the default) |
| `help` / `hilfe` | this list |

👀 on a message means it is working on it; if that fails, it says so.

Documents dropped into the `Inbox` folder of the brain's Seafile library (German or English,
`.pdf`, `.txt`, `.md`) are summarised in English in the next brief.

## How it is put together

```
brain (no secrets, no internet) ──► gateway (credentials, rules, audit) ──► RustiCal, Forgejo (wiki),
                                                                            Seafile, ShopApp, Signal, Ollama
                                                                            (or a hosted open model)
```

- [PLAN.md](PLAN.md): design, decisions and next steps
- [docs/setup-mac.md](docs/setup-mac.md): run it on a Mac with OrbStack and Ollama
- [docs/setup-server.md](docs/setup-server.md): run it on a Linux server with a hosted open model, and move it there from the Mac
- [docs/setup-accounts.md](docs/setup-accounts.md): the brain's Authelia, RustiCal, Seafile and wiki access
- [docs/setup-signal.md](docs/setup-signal.md): register the brain's Signal number
- [SECURITY.md](SECURITY.md)

## Development

```sh
uv sync
uv run pytest
uv run ruff check .
```

Tests use fake upstreams and an invented family; no real data and no real model.

Every pull request that changes something the family can notice adds a line to
[brain/src/brain/CHANGELOG.md](brain/src/brain/CHANGELOG.md). The brain lists its new
features from that file.

## Licence

[MPL-2.0](LICENSE).
