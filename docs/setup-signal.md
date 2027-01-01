# Register the brain's Signal number

The brain uses its own number (a second SIM) through `signal-cli-rest-api`. Register it once;
the keys stay in the `signal_data` volume, or in the folder that `SIGNAL_DATA` names. Back them up
([setup-server.md](setup-server.md), part 4): losing them means registering again.

Set `NUMBER` to the brain's number in international format, e.g. `NUMBER=+49…`.

1. Start Signal alone, reachable only from this computer:

   ```sh
   docker compose -f compose.yaml -f compose.signal-setup.yaml up -d signal
   ```

2. Solve a captcha at https://signalcaptchas.org/registration/generate.html and copy the
   `signalcaptcha://…` link it gives you. Then request the SMS code:

   ```sh
   curl -X POST -H 'Content-Type: application/json' \
     -d '{"captcha": "signalcaptcha://…"}' "http://127.0.0.1:8080/v1/register/$NUMBER"
   ```

3. Enter the code from the SMS:

   ```sh
   curl -X POST "http://127.0.0.1:8080/v1/register/$NUMBER/verify/123456"
   ```

4. Give it a name the family recognises:

   ```sh
   curl -X PUT -H 'Content-Type: application/json' -d '{"name": "Home Brain"}' \
     "http://127.0.0.1:8080/v1/profiles/$NUMBER"
   ```

5. From a family phone, add the brain's number to the family group. Let the brain fetch the
   invitation, then list its groups and copy the group's `id` (it starts with `group.`):

   ```sh
   curl "http://127.0.0.1:8080/v1/receive/$NUMBER" > /dev/null
   curl "http://127.0.0.1:8080/v1/groups/$NUMBER"
   ```

6. Do this right after the steps above, because the open port has no login. Put the number, the group id and the family members as `senders` into
   `config/access.yaml`, then start everything normally. This closes the port again and switches
   Signal to `json-rpc` mode, which the gateway listens to:

   ```sh
   docker compose up -d
   ```

For `senders`, use the member UUIDs that the group listing shows (`members`), one per person,
with a name. Phone numbers are accepted too, but the gateway warns about them in its log: a number can
get a new owner, and with Signal's phone number privacy incoming messages often carry only the UUID. To see which UUID is
whom, have each person write in the group and look at `sourceUuid` in
`curl "http://127.0.0.1:8080/v1/receive/$NUMBER"` (still in setup mode).

Only messages from the listed `senders`, in that group, reach the brain. It only ever posts to
that group (or privately to a listed sender), at most `max_per_day` messages a day. One answer
to each message you write is not counted, so a busy chat can't use up the reminders.

## When it answers in the group

Out of the box, the brain answers commands and messages addressed to it: by its name (with six
letters or more, one typo is fine), with an @mention, or as a reply to one of its messages.

Write `answer all` (`antworte immer`) in the group and it answers without its name too. The
setting survives a restart; `answer by name` (`antworte nur mit Namen`) turns it off, and `help`
shows it. It then stays quiet when a message

- mentions someone else, or is a reply to someone else's message,
- is written to a family member by name ("Sam, can you …", "…, Sam?"). It knows the names under
  `senders` and in `BRAIN_PEOPLE`; "when does Sam have swimming?" is still a question for it,
- answers something a family member was just asked,
- is only "ok", "thanks" or an emoji, or
- arrives late because the computer slept (15 minutes, for questions 3 hours).

The model decides the rest and can choose to stay quiet, so it will sometimes get that wrong. To
follow who talks to whom, the brain keeps the last few group messages for half an hour while
this is on.

👀 on your message means it is working on it. If that fails, it says so. If it finds the message
wasn't for it after all, the 👀 goes away again. No 👀 and no answer means it did not take the
message as meant for it. A remark that isn't a question gets no 👀, only an answer if there is
one.

## Sharing dates as a calendar file

Share an `.ics` file from your phone to the family group or to the private chat with the brain
(Share, then Signal, or attach it as a file in Signal). The brain answers with what is in it.
Reply `save dates` (`termine speichern`) to keep the dates, `save dates as Waste 2027` to choose
the name, or `discard dates`. In a private chat, a plain "yes" or "no" works too. Unanswered
dates are forgotten after a day. `add dates to Waste 2027` puts them into a set you already have
without removing any there, and `merge dates Swimming into School dates` puts two saved sets
together: the brain shows the result and asks first. `undo` takes either back for half an hour.
Said to the brain, your own words work too ("can you merge Swimming with School dates?"). There you
can also say what should become of the entries: "… and join entries on the same date", "shorten the
names in School dates", "leave out the concerts". It shows every new entry before your "yes".

- The dates go to a page in `Notes/Dates/` in the brain's wiki, never into a calendar. They are
  for the whole family, also when you share the file in a private chat.
- The brief shows the ones for today and tomorrow, and you can ask about them.
- A date is posted in the group only if it has a reminder in the file. In the wiki that is the
  `(remind: 2027-01-06 19:00)` at the end of its line; add, change or delete it there.
  At most three reminders per date are taken from the file, the earliest ones, to the minute.
  Changing a line shortly after its reminder was posted can post it once more.
- Sharing the same or a newer file again replaces the days that file covers. Earlier and later
  dates on the page stay.
- `dates` lists what is saved; `forget dates <name>` removes a set.
- Repeating dates are saved about 18 months ahead, at most 500 dates per file.
- Descriptions and guest lists in the file are not kept, only title, time and place.

Other files, such as Word documents, are not read.

## Todos and dates in PDFs, photos and web pages

Share a PDF (a letter from school, say), a photo of a letter or a link to a web page and ask for it: `Brain, check this
for todos and dates`. You can also share it first and ask later the same day (`Brain, check the PDF
for deadlines`). In a private chat, sharing it is enough. The brain answers with a numbered list.

| Answer | What is kept |
|---|---|
| `save all`, `note them`, or yes | everything |
| `save 1 3`, `save all but 2` | those numbers |
| `save todos`, `save dates` | one kind |
| `save with reminders` | everything, and a message in the group at 18:00 the evening before each date |
| `discard` | nothing |

- German works too (`alle speichern`, `speichere 1 und 3`, `notiere die Termine`, `verwerfen`).
- Todos go to `Todos/Family`. One with a due date is posted in the group a week before and the
  evening before, like any other.
- Dates go to the brain's wiki, never into a calendar. A document with four or more dates gets a page
  of its own in `Notes/Dates/`, named after it; `save dates as <name>` gives it another name. Fewer
  go to a shared page. The sign on each line says what kind of date it is:

  | In the list | On the wiki page | Shared page | For | In the brief |
  |---|---|---|---|---|
  | 📅 | no sign | `Notes/Dates/Important` | fixed or important dates, such as school events | the day before and the day |
  | 💡 | 💡 | `Notes/Dates/Optional` | things you might go to, such as a fair or a show | no, only when you ask |
  | ⏳ | ⏳ | `Notes/Dates/Deadlines` | the last day to register for something you can choose | 14 and 3 days before |

  The brain suggests which it is. Say it yourself when you share (`Brain, keep this as
  important`, `Brain, keep this as optional`) or when you answer (`save 1 as important and 2 as
  optional`, `save 3 as deadline`). In German, use `wichtig`, `optional` and `als Frist`. You can
  also change the sign on the wiki page. A date on a shared page keeps the link or the name of the
  letter it is from.
- `want 1 2` puts deadlines on the todo list, and so does `want ski camp` later, once they are saved
  (German: `wollen`). On the dates page they get a ☑, so the brief no longer mentions them.
- `brief: no` at the top of any page in `Notes/Dates/` keeps its dates out of the brief.
- Only the person who asked can answer. An unanswered list is forgotten after a day.
- The model makes the list, so compare it with the letter before you rely on it. With a hosted
  model, the provider sees the text of the letter or page.
- Photos and scanned PDFs (pictures of paper, without text) need a model that can see pictures:
  set `BRAIN_IMAGE_MODEL` (see [setup-server.md](setup-server.md)). Several photos in one message
  are read as the pages of one letter. JPEG, PNG and WebP work.
- Photos in the group are never read, or sent to the model, unless someone asks for it.
- Of long documents, only the first 20,000 characters are read, or the first 8 pages of a scan.
- Web pages are opened without any login or JavaScript, and only on public addresses. Links to your
  own network, or to the machine your calendars, files and wiki run on, are refused. To turn web
  pages off, set `read_links: false` under `signal` in `access.yaml`.

## Private chats

Anyone listed under `senders` can also message the brain's number directly. It answers in that
chat only, and needs no name prefix there ("what's on tomorrow?"). It sees the same data as in
the group, and what it does is the same: `todo:` and `note:` go to the family pages, and
reminders are posted in the family group. Set `direct_messages: false` in `access.yaml` to turn
private chats off. Messages from people not listed are dropped, in the group and 1:1.

## A chat about one wiki

The brain can have a separate Signal group about one wiki, for example your own notes. There it
searches the wiki and answers questions from it, and it can change any page. It explains what it
would do and shows the exact changes, and writes them only after a "yes". Instead of "yes", say what
should be different. `undo` takes the last change back for half an hour; older versions are in the
page's history. `more` shows the rest of something long, and `clear the chat` makes it forget what
you wrote. Otherwise it remembers the chat, and a change that waits, for 12 hours.

Nothing from this wiki is used in the family group, in private chats or in the brief, and this group
sees no calendar, todos or notes of the family. With a hosted model, the provider sees the pages the
brain reads for you.

1. In Forgejo, add the brain's user to the wiki's repository with Write access, and make sure its
   token covers the repository. If a token can't be changed, make a new one that covers all its
   repositories, or one for this wiki alone in a secret file of its own.
2. In Signal, make a new group with the brain's number in it. Everyone in the group can read its
   answers.
3. Find the group's id:

   ```sh
   docker compose exec gateway python -m gateway.groups
   ```

   If the group says "invited, not in it yet", accept the invitation with the id it shows:

   ```sh
   docker compose exec gateway python -m gateway.groups --join 'group.…'
   ```

4. Add a `wiki_chats` entry to `config/access.yaml`, as in `config/access.example.yaml`. The wiki must
   not be listed under `wiki` or `shared_wikis` too. Then start again, so that the new file is read:

   ```sh
   docker compose down && docker compose up -d
   ```

5. Write `help` in the new group. No name is needed there. It stays quiet only when you mention
   someone else or reply to them.
