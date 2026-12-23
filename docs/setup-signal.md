# Register the brain's Signal number

The brain uses its own number (a second SIM) through `signal-cli-rest-api`. Register it once;
the keys stay in the `signal_data` volume. Back that volume up: losing it means registering
again.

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

6. Put the number, the group id and the family members as `senders` into
   `config/access.yaml`, then start everything normally. This closes the port again and switches
   Signal to `json-rpc` mode, which the gateway listens to:

   ```sh
   docker compose up -d
   ```

For `senders`, use the member UUIDs that the group listing shows (`members`), one per person,
with a name. Phone numbers are accepted too, but with Signal's phone number privacy incoming
messages often carry only the UUID, so UUIDs are the reliable choice. To see which UUID is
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
dates are forgotten after a day.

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

Other files (photos, PDFs) are not read.

## Private chats

Anyone listed under `senders` can also message the brain's number directly. It answers in that
chat only, and needs no name prefix there ("what's on tomorrow?"). It sees the same data as in
the group, and what it does is the same: `todo:` and `note:` go to the family pages, and
reminders are posted in the family group. Set `direct_messages: false` in `access.yaml` to turn
private chats off. Messages from people not listed are dropped, in the group and 1:1.
